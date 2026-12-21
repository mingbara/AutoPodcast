"""Synthetic checkpoint restart and data-integrity tests; no private media."""

import json
import multiprocessing
import os
import sqlite3
import wave
from collections.abc import Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.cli as cli
from autopodcast.speech.asr import ASRSegment
from autopodcast.speech.checkpoint import Checkpoint, CheckpointError
from autopodcast.speech.transcript import Transcript
from autopodcast.speech.transcription import TranscriptionOutputError, transcribe_file_with_info


class Backend:
    model_id = "fake"
    checkpoint_key = "fake-v1"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        self.calls += 1
        return [ASRSegment(0, len(pcm) // 32, "synthetic speech")]


def make_wav(path: Path, value: int = 0) -> None:
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        f.writeframes(bytes([value, 0]) * 16000 * 45)


def invoke(source: Path, output: Path, data: Path, checkpoint: Path, backend: Backend) -> None:
    transcribe_file_with_info(source, output, data, backend, checkpoint_path=checkpoint)


def _kill_at_link(
    source: Path, output: Path, data: Path, path: Path, target_name: str, after: bool
) -> None:
    original = os.link

    def interrupted(src: str | Path, dst: str | Path) -> None:
        if Path(dst).name == target_name:
            if after:
                original(src, dst)
            os._exit(73)
        original(src, dst)

    pytest.MonkeyPatch().setattr(os, "link", interrupted)
    invoke(source, output, data, path, Backend())


def test_kill_during_window_publish_resumes_without_partial_result(tmp_path: Path) -> None:
    source, output = tmp_path / "source.wav", tmp_path / "resume.json"
    data, path = tmp_path / "data", tmp_path / "checkpoint.json"
    make_wav(source)
    proc = multiprocessing.get_context("fork").Process(
        target=_kill_at_link, args=(source, output, data, path, "00000001.json", False)
    )
    proc.start()
    proc.join(30)
    assert proc.exitcode == 73 and not output.exists()
    windows = tmp_path / "checkpoint-windows"
    assert (windows / "00000000.json").is_file() and not (windows / "00000001.json").exists()
    first = (windows / "00000000.json").read_bytes()
    resumed = Backend()
    invoke(source, output, data, path, resumed)
    assert resumed.calls == 2 and (windows / "00000000.json").read_bytes() == first
    assert list(windows.glob(".autopodcast-checkpoint-*"))  # no orphan was deleted
    reference_dir = tmp_path / "reference"
    reference_dir.mkdir(mode=0o700)
    reference = Backend()
    clean = tmp_path / "clean.json"
    invoke(source, clean, data, reference_dir / "checkpoint.json", reference)
    a = Transcript.model_validate_json(output.read_bytes())
    b = Transcript.model_validate_json(clean.read_bytes())
    assert reference.calls == 3 and a.segments == b.segments and a.episode_id == b.episode_id


@pytest.mark.parametrize(
    ("target", "resumed_calls"), [("checkpoint.json", 3), ("00000001.json", 1)]
)
def test_kill_immediately_after_link_allows_resume(
    tmp_path: Path, target: str, resumed_calls: int
) -> None:
    source, output, data, path = (
        tmp_path / "source.wav",
        tmp_path / "resume.json",
        tmp_path / "data",
        tmp_path / "checkpoint.json",
    )
    make_wav(source)
    proc = multiprocessing.get_context("fork").Process(
        target=_kill_at_link, args=(source, output, data, path, target, True)
    )
    proc.start()
    proc.join(30)
    assert proc.exitcode == 73 and not output.exists()
    backend = Backend()
    invoke(source, output, data, path, backend)
    assert backend.calls == resumed_calls and output.exists()


def test_cli_reuses_all_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source.wav"
    make_wav(source)
    backend = Backend()
    monkeypatch.setattr(cli, "XASRBackend", lambda _: backend)
    args = [
        "transcribe",
        str(source),
        "--model-dir",
        str(tmp_path),
        "--data-dir",
        str(tmp_path / "data"),
        "--checkpoint",
        str(tmp_path / "checkpoint.json"),
        "--output",
        str(tmp_path / "one.json"),
    ]
    first = CliRunner().invoke(cli.app, args)
    assert first.exit_code == 0, first.output
    assert backend.calls == 3
    args[-1] = str(tmp_path / "two.json")
    second = CliRunner().invoke(cli.app, args)
    assert second.exit_code == 0, second.output
    assert backend.calls == 3


@pytest.mark.parametrize("case", ["ok", "gap", "corrupt", "in-use", "missing-lock"])
def test_checkpoint_status_checks_saved_records_without_audio_or_asr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    source, output, data, path = (
        tmp_path / "source.wav",
        tmp_path / "output.json",
        tmp_path / "data",
        tmp_path / "checkpoint.json",
    )
    make_wav(source)
    invoke(source, output, data, path, Backend())
    source.unlink()
    windows = tmp_path / "checkpoint-windows"
    lock = tmp_path / "checkpoint.json.lock"
    record = windows / "00000001.json"
    holder = None
    if case == "gap":
        record.unlink()
    elif case == "corrupt":
        payload = json.loads(record.read_bytes())
        payload["transcript"] = "private sentinel"
        record.write_text(json.dumps(payload), encoding="utf-8")
    elif case == "in-use":
        identity = json.loads(path.read_bytes())
        holder = Checkpoint(path, identity["audio_sha256"], identity["backend"])
    elif case == "missing-lock":
        lock.unlink()

    def no_asr(*args: object) -> None:
        pytest.fail("checkpoint status must not initialize ASR")

    monkeypatch.setattr(cli, "XASRBackend", no_asr)
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    try:
        result = CliRunner().invoke(cli.app, ["checkpoint-status", str(path)])
    finally:
        if holder is not None:
            holder.close()
    assert before == {
        p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    }
    assert "private sentinel" not in result.output and "synthetic speech" not in result.output
    if case == "ok":
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {
            "version": 3,
            "saved_windows": 3,
            "stored_results_verified": True,
            "source_pcm_verified": False,
        }
    else:
        assert result.exit_code == 1 and not result.stdout
        reason = {
            "gap": "missing windows",
            "corrupt": "result hash mismatch",
            "in-use": "in use",
            "missing-lock": "Cannot read checkpoint files",
        }
        assert reason[case] in result.stderr


def test_rejects_changed_source_backend_and_pcm(tmp_path: Path) -> None:
    source, output, data, path = (
        tmp_path / "source.wav",
        tmp_path / "output.json",
        tmp_path / "data",
        tmp_path / "checkpoint.json",
    )
    make_wav(source)
    invoke(source, output, data, path, Backend())
    output.unlink()
    changed = Backend()
    changed.checkpoint_key = "fake-v2"
    with pytest.raises(CheckpointError, match="do not match"):
        invoke(source, output, data, path, changed)
    assert not output.exists() and changed.calls == 0
    make_wav(source, 1)
    with pytest.raises(CheckpointError, match="do not match"):
        invoke(source, output, data, path, Backend())
    make_wav(source)
    window = tmp_path / "checkpoint-windows/00000000.json"
    record = json.loads(window.read_bytes())
    record["pcm_hash"] = "0" * 64
    window.write_text(json.dumps(record))
    with pytest.raises(CheckpointError, match="PCM"):
        invoke(source, output, data, path, Backend())
    assert not output.exists()


def test_cached_transcript_corruption_is_not_published(tmp_path: Path) -> None:
    source, output, data, path = (
        tmp_path / "source.wav",
        tmp_path / "result.json",
        tmp_path / "data",
        tmp_path / "checkpoint.json",
    )
    make_wav(source)
    invoke(source, output, data, path, Backend())
    output.unlink()
    window = tmp_path / "checkpoint-windows/00000000.json"
    record = json.loads(window.read_bytes())
    record["transcript"] = record["transcript"].replace("synthetic", "dangerous")
    window.write_text(json.dumps(record))
    backend = Backend()
    with pytest.raises(CheckpointError, match="result hash mismatch"):
        invoke(source, output, data, path, backend)
    assert backend.calls == 0 and not output.exists()


def test_old_sqlite_checkpoint_and_journal_remain_untouched(tmp_path: Path) -> None:
    old = tmp_path / "checkpoint.sqlite3"
    with sqlite3.connect(old) as db:
        db.execute("CREATE TABLE identity (value TEXT)")
        db.execute("INSERT INTO identity VALUES ('old')")
    journal = Path(str(old) + "-journal")
    journal.write_bytes(b"unrelated data")
    before = old.read_bytes()
    with pytest.raises(CheckpointError, match="checkpoint.json"):
        Checkpoint(old, "a" * 64, "key")
    assert old.read_bytes() == before and journal.read_bytes() == b"unrelated data"


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_unrelated_sqlite_sidecars_are_never_opened(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "checkpoint.json"
    sidecar = tmp_path / ("checkpoint.sqlite3" + suffix)
    sidecar.write_bytes(b"do not touch")
    first = Checkpoint(path, "a" * 64, "key")
    first.close()
    second = Checkpoint(path, "a" * 64, "key")
    second.close()
    assert sidecar.read_bytes() == b"do not touch"


def test_large_escaped_window_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    part = Transcript.model_validate(
        {
            "schema_version": "1.0",
            "episode_id": "ep",
            "transcript_id": "tr",
            "asr_model": "fake",
            "segments": [{"id": "s", "start_ms": 0, "end_ms": 1, "raw_text": "\x00" * 1_000_000}],
        }
    )
    checkpoint = Checkpoint(path, "a" * 64, "key")
    checkpoint.put(bytes(32), part)
    checkpoint.close()
    checkpoint = Checkpoint(path, "a" * 64, "key")
    assert checkpoint.get(bytes(32)) == part
    checkpoint.close()


def test_lock_exclusive_missing_window_and_excess_window(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    c = Checkpoint(path, "a" * 64, "key")
    try:
        with pytest.raises(CheckpointError, match="already in use"):
            Checkpoint(path, "a" * 64, "key")
    finally:
        c.close()
    source, output = tmp_path / "source.wav", tmp_path / "output.json"
    make_wav(source)
    # Use another directory for a different identity.
    sub = tmp_path / "sub"
    sub.mkdir(mode=0o700)
    path = sub / "checkpoint.json"
    invoke(source, output, tmp_path / "data", path, Backend())
    output.unlink()
    (sub / "checkpoint-windows/00000000.json").unlink()
    with pytest.raises(CheckpointError, match="missing windows"):
        invoke(source, output, tmp_path / "data", path, Backend())
    assert not output.exists()


def test_window_permissions_and_hardlinks_are_checked(tmp_path: Path) -> None:
    source, output, data, path = (
        tmp_path / "source.wav",
        tmp_path / "output.json",
        tmp_path / "data",
        tmp_path / "checkpoint.json",
    )
    make_wav(source)
    invoke(source, output, data, path, Backend())
    output.unlink()
    window = tmp_path / "checkpoint-windows/00000000.json"
    window.chmod(0o644)
    with pytest.raises(CheckpointError, match="private regular files"):
        invoke(source, output, data, path, Backend())
    window.chmod(0o600)
    alias = tmp_path / "outside-alias"
    os.link(window, alias)
    with pytest.raises(CheckpointError, match="hardlinks"):
        invoke(source, output, data, path, Backend())
    assert not output.exists()


def test_excess_window_blocks_publication(tmp_path: Path) -> None:
    source, output, data, path = (
        tmp_path / "source.wav",
        tmp_path / "output.json",
        tmp_path / "data",
        tmp_path / "checkpoint.json",
    )
    make_wav(source)
    invoke(source, output, data, path, Backend())
    output.unlink()
    (tmp_path / "checkpoint-windows/00000003.json").write_bytes(b"extra")
    with pytest.raises(CheckpointError, match="beyond decoded audio"):
        invoke(source, output, data, path, Backend())
    assert not output.exists()


def test_existing_public_lock_is_rejected_without_modification(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    lock = tmp_path / "checkpoint.json.lock"
    lock.write_bytes(b"existing lock")
    lock.chmod(0o644)
    with pytest.raises(CheckpointError, match="lock must be private"):
        Checkpoint(path, "a" * 64, "key")
    assert lock.read_bytes() == b"existing lock" and not path.exists()


def test_unexpected_permissions_and_hardlinks_rejected(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    path.touch(mode=0o644)
    path.chmod(0o644)
    with pytest.raises(CheckpointError, match="private regular files"):
        Checkpoint(path, "a" * 64, "key")
    path.unlink()
    first = Checkpoint(path, "a" * 64, "key")
    first.close()
    alias = tmp_path / "alias"
    os.link(path, alias)
    with pytest.raises(CheckpointError, match="hardlinks"):
        Checkpoint(path, "a" * 64, "key")


def test_checkpoint_paths_cannot_overlap_input_output(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    make_wav(source)
    data = tmp_path / "data"
    windows = tmp_path / "checkpoint-windows"
    windows.mkdir(mode=0o700)
    output = windows / "00000000.json"
    with pytest.raises(CheckpointError, match="conflict"):
        invoke(source, output, data, tmp_path / "checkpoint.json", Backend())
    assert not output.exists()
    (data / "audio").mkdir(parents=True, exist_ok=True)
    with pytest.raises(TranscriptionOutputError, match="audio storage"):
        invoke(source, data / "audio" / "x", data, tmp_path / "checkpoint.json", Backend())
