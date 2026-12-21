"""Offline tests of sample selection, manifest publication and the CLI."""

import io
import subprocess
import tomllib
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.machinery import PathFinder
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.datasets.ascend import Ascend, Clip, Row, _clip, _row
from autopodcast.datasets.dataset_evaluation import score
from autopodcast.datasets.dataset_http import DatasetError, Download
from autopodcast.datasets.dataset_sync import read_lock, require_approved, sync
from autopodcast.datasets.test_data import (
    PROJECT,
    DownloadSettings,
    Location,
    Lock,
    Selection,
    Source,
    Store,
    atomic_write,
    inspect_audio,
    json_bytes,
    load_config,
    sha256,
)

REVISION = "a" * 40
SHARD = "main/test-00000-of-00001.parquet"


def test_pyright_resolves_backend_without_editable_install() -> None:
    config = tomllib.loads((PROJECT / "pyproject.toml").read_text())
    roots = [str(PROJECT / path) for path in config["tool"]["pyright"]["extraPaths"]]
    package = PathFinder.find_spec("autopodcast", roots)
    assert package is not None
    assert package.origin == str(PROJECT / "apps/backend/autopodcast/__init__.py")


def wav(frames: int = 100, amplitude: int = 0) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 100, frames, "NONE", "not compressed"))
        stream.writeframes(amplitude.to_bytes(2, "little") * frames)
    return output.getvalue()


@pytest.fixture
def setup(tmp_path: Path) -> tuple[Store, Source, Selection, DownloadSettings, Clip]:
    config = load_config(PROJECT)
    source = config.datasets["ascend"]
    selection = Selection(split="test", min_duration=0.9, max_duration=1.1, counts={"mixed": 1})
    row = Row(
        id="00001",
        language="mixed",
        duration=1.0,
        transcription="測試 audio。  ",
        original_speaker_id=1,
    )
    location = Location(source_id=row.id, language=row.language, shard=SHARD, group=0, row=1)
    return (
        Store(tmp_path, Path(".test-data")),
        source,
        selection,
        config.download,
        _clip(location, row, wav(), selection),
    )


def test_dataset_root_stays_at_checkout() -> None:
    assert PROJECT == Path(__file__).resolve().parents[2]
    assert (PROJECT / "config/datasets.lock.json").is_file()


def test_config_and_invalid_lock(tmp_path: Path) -> None:
    config = load_config(PROJECT)
    assert config.download.max_download_mb == 250
    assert config.datasets["ascend"].selection is not None
    assert config.datasets["ascend"].selection.counts == {"mixed": 20, "zh": 5, "en": 5}
    bad = tmp_path / "lock.json"
    bad.write_text('{"revision": "main", "full_transcript": "synthetic"}')
    with pytest.raises(DatasetError, match="Invalid ASCEND lock"):
        read_lock(bad)
    with pytest.raises(ValidationError):
        Selection(split="test", min_duration=5, max_duration=2, counts={"mixed": 1})


def test_invalid_and_truncated_audio() -> None:
    selection = Selection(split="test", min_duration=0.9, max_duration=1.1, counts={"mixed": 1})
    with pytest.raises(DatasetError, match="PCM WAV"):
        inspect_audio(b"not a wav", selection)
    with pytest.raises(DatasetError, match="truncated"):
        inspect_audio(wav()[:-2], selection)
    with pytest.raises(DatasetError, match="outside"):
        inspect_audio(wav(80), selection)


@pytest.mark.parametrize("transcription", ["", "   ", None])
def test_invalid_schema_and_missing_transcript(transcription: str | None) -> None:
    with pytest.raises(DatasetError, match="transcript"):
        _row(
            {
                "id": "00001",
                "language": "mixed",
                "duration": 1.0,
                "transcription": transcription,
                "original_speaker_id": 1,
            }
        )
    with pytest.raises(DatasetError, match="schema"):
        _row({"url": "not an id"})


class Table:
    def __init__(self, rows: list[dict[str, Any]], audio: list[bytes]) -> None:
        self.rows = rows
        self.audio = audio

    def to_pylist(self) -> list[dict[str, Any]]:
        return self.rows

    def column(self, name: str) -> list["Cell"]:
        assert name == "audio"
        return [Cell(payload) for payload in self.audio]


class Cell:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def as_py(self) -> dict[str, bytes]:
        return {"bytes": self.payload}


def test_selection_filters_and_is_deterministic(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, source, _, _, _ = setup
    selection = Selection(split="test", min_duration=0.9, max_duration=1.1, counts={"mixed": 2})
    reader = Ascend(source, REVISION, selection, Download(100, 1, 0))
    reader.shards = [SHARD]

    data = [
        ("zh", 1.0, "測試"),
        ("mixed", 0.5, "測試 audio"),
        ("mixed", 1.0, "no switch"),
        ("mixed", 1.0, "請聯絡 audio@example.test"),
        ("mixed", 1.0, "測試 audio。 "),
        ("mixed", 1.0, "測試 another"),
        ("mixed", 1.0, "測試 final"),
    ]
    rows = [
        {
            "id": f"{index:05d}",
            "language": lang,
            "duration": seconds,
            "transcription": text,
            "original_speaker_id": 1,
        }
        for index, (lang, seconds, text) in enumerate(data)
    ]

    class Parquet:
        num_row_groups = 1

        def read_row_group(self, group: int, columns: list[str], use_threads: bool) -> Table:
            assert group == 0 and not use_threads
            return Table(rows, [wav(100)] * 6 + [wav(100, 1)])

    @contextmanager
    def parquet(shard: str) -> Iterator[Parquet]:
        assert shard == SHARD
        yield Parquet()

    monkeypatch.setattr(reader, "_parquet", parquet)
    actual = reader.select(1024)
    assert [clip.locked.source_id for clip in actual] == ["00004", "00006"]
    assert actual == reader.select(1024)
    assert actual[0].transcript.decode() == "測試 audio。 "
    with pytest.raises(DatasetError, match="storage budget"):
        reader.select(220)
    rows[1]["id"] = rows[0]["id"]
    with pytest.raises(DatasetError, match="Duplicate"):
        reader.select(1024)


def test_sync_review_and_corruption(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, source, selection, settings, clip = setup
    requests = []

    def select(self: Ascend, limit: int) -> list[Clip]:
        requests.append("initial")
        return [clip]

    def repair(self: Ascend, missing: list[tuple[Any, bytes | None]]) -> Iterator[Clip]:
        assert missing[0][0] == clip.locked
        requests.append("text-only" if missing[0][1] == clip.audio else "audio")
        yield clip

    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", select)
    monkeypatch.setattr(Ascend, "restore", repair)

    lock, manifest, _ = sync(store, source, REVISION, selection, settings, None)
    assert manifest.samples["mixed_001"].review_status == "pending_review"
    assert read_lock(store.path("selection.json")) == lock
    entry = manifest.samples["mixed_001"]
    assert entry.audio_sha256 == sha256(clip.audio)
    assert entry.transcript_sha256 == sha256(clip.transcript)
    with pytest.raises(DatasetError, match="Approve"):
        require_approved(manifest)
    with store.locked(write=True):
        reviewed = store.review(lock, source, "mixed_001", "approved")
    assert reviewed.reviewed_at is not None
    assert require_approved(store.verify(lock, source)) == {"mixed_001": reviewed}
    after, verified, transfer = sync(store, source, REVISION, selection, settings, lock)
    assert after == lock and transfer == 0
    assert verified.samples["mixed_001"] == reviewed
    assert requests == ["initial"]
    transcript = store.path(entry.transcript_path)
    transcript.write_bytes(b"changed")
    with pytest.raises(DatasetError, match=r"corrupt .*mixed_001"):
        store.verify(lock, source)
    _, repaired, _ = sync(store, source, REVISION, selection, settings, lock)
    assert requests == ["initial", "text-only"]
    assert transcript.read_bytes() == clip.transcript
    assert repaired.samples["mixed_001"].review_status == "pending_review"
    store.path(entry.audio_path).unlink()
    sync(store, source, REVISION, selection, settings, lock)
    assert requests[-1] == "audio"

    with pytest.raises(ValidationError, match="duplicate"):
        Lock.model_validate({**lock.model_dump(), "samples": [clip.locked, clip.locked]})


def test_interrupted_publication_needs_manifest(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, source, selection, settings, clip = setup
    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [clip])
    write = store.write

    def interrupt(relative: str, payload: bytes) -> None:
        if relative == "manifest.json":
            raise KeyboardInterrupt
        write(relative, payload)

    with monkeypatch.context() as patch:
        patch.setattr(store, "write", interrupt)
        with pytest.raises(KeyboardInterrupt):
            sync(store, source, REVISION, selection, settings, None)
    lock = read_lock(store.path("selection.json"))
    with pytest.raises(DatasetError, match="manifest missing"):
        store.verify(lock, source)

    def repair(self: Ascend, missing: list[tuple[Any, bytes | None]]) -> Iterator[Clip]:
        assert missing == [(clip.locked, clip.audio)]
        yield clip

    monkeypatch.setattr(Ascend, "restore", repair)
    assert sync(store, source, REVISION, selection, settings, None)[0] == lock


def test_atomic_publication_leaves_old_file_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dest = tmp_path / "manifest"
    dest.write_bytes(b"old")

    def fail(path: Path, target: Path) -> Path:
        assert path != target
        raise OSError("fail")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="fail"):
        atomic_write(dest, b"new")
    assert dest.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [dest]


def test_path_restriction_and_clean(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
) -> None:
    store, _, _, _, _ = setup
    with pytest.raises(DatasetError, match="--output-dir"):
        Store(store.root.parent, Path(".test-data/../outside"))
    with store.locked(write=True):
        store.owned(create=True)
        with pytest.raises(DatasetError, match="relative path"):
            store.path("../../outside")
        (store.directory / "escape").symlink_to(store.root.parent, target_is_directory=True)
        with pytest.raises(DatasetError, match="Unsafe"):
            store.path("escape/audio")
        unrelated = store.path("keep.txt")
        unrelated.write_text("unrelated")
        store.clean()
        assert unrelated.read_text() == "unrelated"


def test_cli_dry_run_and_offline(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, source, selection, settings, clip = setup
    project = store.root.parent
    config = load_config(PROJECT)
    config.datasets["ascend"].selection = selection
    monkeypatch.setattr("autopodcast.test_data_cli.PROJECT", project)
    monkeypatch.setattr("autopodcast.test_data_cli.load_config", lambda project: config)
    path = project / "config/datasets.lock.json"
    lock = Lock(
        repository="CAiRE/ASCEND",
        revision=REVISION,
        license="CC-BY-SA-4.0",
        selection=selection,
        samples=[clip.locked],
    )
    atomic_write(path, json_bytes(lock))

    def fail(*args: object) -> None:
        pytest.fail("Network reached during offline or dry-run command")

    runner = CliRunner()
    monkeypatch.setattr(Download, "get", fail)
    dry = runner.invoke(app, ["test-data", "--dry-run"])
    assert dry.exit_code == 0 and REVISION in dry.output
    assert not store.root.exists()
    absent = runner.invoke(app, ["test-data", "--offline"])
    assert absent.exit_code == 1 and "make test-data" in absent.output
    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [clip])
    sync(store, source, REVISION, selection, settings, None)
    cached = runner.invoke(app, ["test-data", "--offline"])
    assert cached.exit_code == 0 and "0 response-body bytes" in cached.output
    review = runner.invoke(app, ["test-data", "--review", "--language", "en"])
    assert review.exit_code == 1 and "Local selection missing" in review.output
    assert not (store.root / "profiles").exists()
    opt_in = runner.invoke(app, ["test-data", "--dataset", "cs-dialogue"])
    assert opt_in.exit_code == 1 and "opt-in" in opt_in.output


def test_git_dataset_exclusion() -> None:
    if not (PROJECT / ".git").exists():
        pytest.skip("Git checkout required")
    paths = [
        ".test-data/",
        ".test-data/ascend/audio/mixed_001.wav",
        ".test-data/ascend/transcripts/mixed_001.txt",
    ]
    check = subprocess.run(
        ["git", "check-ignore", "-v", *paths],
        cwd=PROJECT,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert check.stdout.count("/.test-data/") == len(paths)
    tracked = subprocess.run(
        ["git", "ls-files", "--", ".test-data/"],
        cwd=PROJECT,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert not tracked.stdout


def test_mixed_evaluation() -> None:
    reference = "軟體，Don’t DROP １,２０３.５。"
    raw = "软件 don't drop 1203.5"
    metrics = score(reference, raw, han_map={ord("軟"): "软", ord("體"): "件"})
    assert metrics["mer"]["rate"] == metrics["cer"]["rate"] == metrics["wer"]["rate"] == 0
    assert metrics["english_recall"] == 1
    translated = score(reference, "software")
    assert translated["mer"]["deletions"] > 0
    assert translated["missing_language"] == ["zh"]
    assert translated["english_recall"] == 0


def test_cleanup_checks_output_ownership_and_ignores_unlisted_files(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, source, selection, settings, clip = setup
    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [clip])
    _, manifest, _ = sync(store, source, REVISION, selection, settings, None)
    unknown = store.path("audio/mixed_002.wav")
    unknown.write_bytes(wav(100, 1))
    temp = store.path("transcripts/.autopodcast-user-file")
    temp.write_text("keep me")
    store.write("outputs/benchmark.json", b'{"format":"user-notes"}')
    manifest.samples["mixed_002"] = manifest.samples["mixed_001"]
    store.write("manifest.json", json_bytes(manifest))
    with store.locked(write=True):
        store.clean()
    assert unknown.is_file() and temp.is_file()
    assert store.path("outputs/benchmark.json").read_bytes() == b'{"format":"user-notes"}'
    assert not store.path("audio/mixed_001.wav").exists()


def test_invalid_custom_lock_never_reselects(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
) -> None:
    store, source, selection, settings, _ = setup
    with store.locked(write=True):
        store.owned(create=True)
        store.write("selection.json", b"corrupt")
    with pytest.raises(DatasetError, match="Local profile lock is invalid"):
        sync(store, source, REVISION, selection, settings, None)
    assert store.path("selection.json").read_bytes() == b"corrupt"


def test_rejected_payload_excluded_and_decision_preserved_on_repair(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, source, selection, settings, clip = setup
    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [clip])
    monkeypatch.setattr(Ascend, "restore", lambda self, missing: iter([clip]))
    lock, _, _ = sync(store, source, REVISION, selection, settings, None)
    with store.locked(write=True):
        rejected = store.review(lock, source, "mixed_001", "rejected")
    audio = store.path(rejected.audio_path)
    audio.unlink()
    assert store.verify(lock, source, include_rejected=False).samples["mixed_001"] == rejected
    with pytest.raises(DatasetError, match=r"corrupt .*mixed_001"):
        store.verify(lock, source)
    _, verified, _ = sync(store, source, REVISION, selection, settings, lock)
    assert verified.samples["mixed_001"] == rejected
    assert audio.read_bytes() == clip.audio


def test_store_write_skips_read_of_oversized_existing_file(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, *_ = setup
    with store.locked(write=True):
        store.owned(create=True)
        payload = store.path("file")
        with payload.open("wb") as sparse:
            sparse.truncate(128 * 1024 * 1024)
        original = Path.open

        def protect_existing(path: Path, *args: Any, **kwargs: Any) -> Any:
            assert path != payload
            return original(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", protect_existing)
            store.write("file", b"replacement")
    assert payload.read_bytes() == b"replacement"


def test_offline_reports_locked_quota_shortfall(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, source, selection, settings, clip = setup
    config = load_config(PROJECT)
    selection.counts["mixed"] = 2
    config.datasets["ascend"].selection = selection
    monkeypatch.setattr("autopodcast.test_data_cli.PROJECT", store.root.parent)
    monkeypatch.setattr("autopodcast.test_data_cli.load_config", lambda project: config)
    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [clip])
    lock, _, _ = sync(store, source, REVISION, selection, settings, None)
    atomic_write(store.root.parent / "config/datasets.lock.json", json_bytes(lock))
    result = CliRunner().invoke(app, ["test-data", "--offline"])
    assert result.exit_code == 1
    assert "mixed=1" in result.output and "Selection shortfall" in result.output


def test_restore_clip_from_locked_location(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip],
) -> None:
    _, _, selection, _, clip = setup
    row = Row(
        id=clip.locked.source_id,
        language=clip.locked.language,
        duration=1.0,
        transcription=clip.transcript.decode(),
        original_speaker_id=clip.speaker_id,
    )
    assert _clip(clip.locked, row, clip.audio, selection) == clip


def test_shortened_selection_retires_old_samples_before_lock_publication(
    setup: tuple[Store, Source, Selection, DownloadSettings, Clip], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, source, selection, settings, first = setup
    second = _clip(
        Location(source_id="00002", language="mixed", shard=SHARD, group=0, row=2),
        Row(
            id="00002",
            language="mixed",
            duration=1,
            transcription="另一段 audio",
            original_speaker_id=1,
        ),
        wav(amplitude=1),
        selection,
    )
    expanded = selection.model_copy(update={"counts": {"mixed": 2}})
    monkeypatch.setattr(Ascend, "verify_source", lambda self: None)
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [first, second])
    old, _, _ = sync(store, source, REVISION, expanded, settings, None)
    assert store.path("audio/mixed_002.wav").is_file()
    monkeypatch.setattr(Ascend, "select", lambda self, limit: [first])
    write = store.write

    def interrupt(relative: str, payload: bytes) -> None:
        if relative == "selection.json":
            raise KeyboardInterrupt
        write(relative, payload)

    with monkeypatch.context() as patch:
        patch.setattr(store, "write", interrupt)
        with pytest.raises(KeyboardInterrupt):
            sync(store, source, REVISION, selection, settings, old, update_lock=True)
    assert store.local_lock() == old
    assert not store.path("audio/mixed_002.wav").exists()
    assert not store.path("transcripts/mixed_002.txt").exists()
    updated, manifest, _ = sync(store, source, REVISION, selection, settings, old, update_lock=True)
    assert updated.counts() == {"mixed": 1}
    assert set(manifest.samples) == {"mixed_001"}
