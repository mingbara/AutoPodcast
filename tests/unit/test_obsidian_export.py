"""Offline CLI acceptance and non-overwrite regressions for Obsidian notes."""

import hashlib
import json
import os
import re
import wave
from dataclasses import dataclass
from pathlib import Path

import pytest
from markdown_it import MarkdownIt
from typer.testing import CliRunner

import autopodcast.cli as cli
from autopodcast.episodes.episode_labels import FILENAME as DISPLAY_FILE
from autopodcast.speech.asr import ASRSegment


@dataclass(frozen=True)
class Episode:
    transcript: Path
    data_dir: Path
    note_dir: Path
    task_id: str
    result: Path
    episode_id: str

    @property
    def base(self) -> Path:
        return self.note_dir / f"Episode-{hashlib.sha256(self.episode_id.encode()).hexdigest()}.md"

    def export(
        self, *, ok: bool = True, root: Path | None = None, revision: str | None = None
    ) -> str:
        return command(
            "export",
            self.task_id,
            "--transcript",
            str(self.transcript),
            "--data-dir",
            str(self.data_dir),
            "--export-dir",
            str(root or self.note_dir),
            *(["--revision", revision] if revision is not None else []),
            ok=ok,
        )


def command(*args: str, ok: bool = True) -> str:
    result = CliRunner().invoke(cli.app, list(args))
    assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
    return result.output


_PAYLOAD = "![[private.png]] [x](https://example.invalid) <img src=x> %%comment%% &lt;"


@pytest.fixture
def episode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Episode:
    class FakeASR:
        model_id = "fixture-model"

        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            assert len(pcm) == 16_000 * 2
            return [ASRSegment(10, 450, "今天討論 AI。"), ASRSegment(510, 900, "English excerpt")]

    audio = tmp_path / "synthetic.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(32000))
    transcript = tmp_path / "transcript.json"
    data_dir, note_dir = tmp_path / "data", tmp_path / "notes"
    note_dir.mkdir()
    monkeypatch.setattr(cli, "XASRBackend", lambda _: FakeASR())
    command(
        "transcribe",
        str(audio),
        "--model-dir",
        str(tmp_path),
        "--output",
        str(transcript),
        "--data-dir",
        str(data_dir),
    )
    receipt = json.loads(
        command("summary", "prepare", str(transcript), "--data-dir", str(data_dir))
    )
    package = Path(receipt["package"])
    m = json.loads((package / "manifest.json").read_bytes())
    s = {
        k: m[k] for k in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
    }
    one = {"text": "摘要 AI", "segment_ids": ["segment-1"]}
    two = {"text": _PAYLOAD, "segment_ids": ["segment-2"]}
    s.update(
        coverage={"status": "complete", "chunk_ids": ["c001"]},
        tldr=[one],
        executive_summary=[one],
        detailed_summary=[two],
        key_points=[one],
        chapters=[{"title": "Intro", "summary": "章節", "segment_ids": ["segment-1"]}],
        concepts=[
            {
                "term": "AI",
                "source_explanation": "解釋",
                "ai_context": "補充",
                "segment_ids": ["segment-1"],
            }
        ],
        claims=[
            {
                "speaker": None,
                "claim": "A claim",
                "verification_status": "unverified",
                "evidence_segment_ids": ["segment-2"],
            }
        ],
        quotes=[{"quote": "English excerpt", "segment_ids": ["segment-2"]}],
        references=[two],
        critical_analysis=[one],
        actionable_insights=[one],
        open_questions=[two],
    )
    response = tmp_path / "response.json"
    response.write_text(json.dumps(s), encoding="utf-8")
    command(
        "summary",
        "import",
        m["task_id"],
        str(response),
        "--transcript",
        str(transcript),
        "--data-dir",
        str(data_dir),
    )
    return Episode(
        transcript, data_dir, note_dir, m["task_id"], package / "validated.json", m["episode_id"]
    )


def test_transcribe_prepare_import_export_and_reuse(episode: Episode) -> None:
    original = episode.transcript.read_bytes()
    for suffix, separator in ((".srt", ","), (".vtt", ".")):
        output = episode.transcript.with_suffix(suffix)
        command("subtitles", str(episode.transcript), "--output", str(output))
        text = output.read_text(encoding="utf-8")
        assert f"00:00:00{separator}010 --> 00:00:00{separator}450\n今天討論 AI。" in text
    receipt = json.loads(episode.export())
    note = episode.base
    assert receipt == {"path": str(note), "reused": False}
    assert note.stat().st_mode & 0o077 == 0
    generated = note.read_text(encoding="utf-8")
    assert _PAYLOAD not in generated and "摘要 AI" not in json.dumps(receipt)
    # This exporter emits one literal JSON value per YAML property (a YAML subset).
    opening, yaml, body = generated.split("---\n", 2)
    assert not opening
    props = {
        key: json.loads(value) for key, value in (line.split(": ", 1) for line in yaml.splitlines())
    }
    assert props == dict(
        episode_id=episode.episode_id,
        transcript_id=json.loads(original)["transcript_id"],
        task_id=episode.task_id,
        transcript_hash=hashlib.sha256(original).hexdigest(),
        summary_provider="manual",
        summary_language="zh-TW",
        podcast=None,
        date=None,
        source_url=None,
        duration_ms=None,
        languages=[],
        tags=["podcast"],
    )
    refs = re.findall(r"\[\[#\^(seg-\d+)\|來源 \d+\]\]", body)
    assert refs and set(refs) == set(re.findall(r" \^(seg-\d+)$", body, re.M)) == {"seg-1", "seg-2"}
    assert re.search(r"## TL;DR\n\n摘要 AI \[\[#\^seg-1\|", body)
    assert re.search(r"## 詳細摘要\n\n.* \[\[#\^seg-2\|", body)
    assert "00:00:00.010–00:00:00.450" in body and "今天討論 AI" in body
    assert "00:00:00.510–00:00:00.900" in body and "English excerpt ^seg-2" in body
    rendered = MarkdownIt("commonmark").render(body)
    assert "![[private.png]] [x](https://example.invalid)" in rendered
    assert all(x not in rendered for x in ("<img", "<a href", "<script"))
    assert json.loads(episode.export()) == {"path": str(note), "reused": True}
    note.write_text(generated + "我的手寫心得\n", encoding="utf-8")
    assert json.loads(episode.export())["reused"]
    assert note.read_text(encoding="utf-8") == generated + "我的手寫心得\n"
    assert list(episode.note_dir.iterdir()) == [note]
    assert episode.transcript.read_bytes() == original


@pytest.mark.parametrize(
    "damage", ["task", "audio", "malformed", "size", "version", "control", "length"]
)
def test_local_labels_reject_or_ignore_bad_sidecars(episode: Episode, damage: str) -> None:
    episode.export()
    original = episode.base.read_bytes() + b"Preserve this handwritten note.\n"
    episode.base.write_bytes(original)
    marker = "Private display label"
    record = {
        "version": 1,
        "task_id": episode.task_id,
        "audio_sha256": episode.episode_id.removeprefix("sha256:"),
        "labels": {"title": marker},
    }
    if damage == "task":
        record["task_id"] = "task_" + "0" * 32
    elif damage == "audio":
        record["audio_sha256"] = "0" * 64
    elif damage == "version":
        record["version"] = 2
    elif damage == "control":
        record["labels"] = {"title": marker + "\x1b"}
    elif damage == "length":
        record["labels"] = {"title": marker * 10}
    raw = json.dumps(record).encode()
    if damage == "malformed":
        raw = raw[:-1]
    elif damage == "size":
        raw += b" " * 4096
    (episode.data_dir / DISPLAY_FILE).write_bytes(raw)
    outcome = episode.export(ok=damage == "task")
    if damage == "task":
        assert json.loads(outcome) == {"path": str(episode.base), "reused": True}
    else:
        assert "episode display metadata" in outcome.lower()
    assert marker not in outcome
    assert episode.base.read_bytes() == original and list(episode.note_dir.iterdir()) == [
        episode.base
    ]


def test_summary_revision_roundtrip_is_private_and_preserves_prior_note(
    episode: Episode, tmp_path: Path
) -> None:
    original = episode.result.read_bytes()
    transcript = episode.transcript.read_bytes()
    args = (
        episode.task_id,
        "--transcript",
        str(episode.transcript),
        "--data-dir",
        str(episode.data_dir),
    )
    draft = tmp_path / "draft.json"
    prepare = ("summary", "revision-prepare", *args, "--output", str(draft))
    assert json.loads(command(*prepare))["draft"] == str(draft)
    assert draft.stat().st_mode & 0o777 == 0o600
    value = json.loads(draft.read_bytes())
    assert value == json.loads(original)["summary"]
    assert "already exists" in command(*prepare, ok=False)
    import_args = ("summary", "revision-import", *args, str(draft))
    assert "unchanged" in command(*import_args, ok=False)
    value["tldr"][0]["text"] = "修訂摘要"
    value["quotes"] = []
    draft.write_text(json.dumps(value), encoding="utf-8")
    saved = json.loads(command(*import_args))
    revision = saved["revision"]
    result = Path(saved["validated"])
    assert re.fullmatch(r"[0-9a-f]{64}", revision)
    assert result == episode.result.parent / "revisions" / f"{revision}.json"
    assert result.stat().st_mode & 0o777 == 0o600
    assert result.parent.stat().st_mode & 0o777 == 0o700
    assert saved["reused"] is False
    assert json.loads(command(*import_args)) == dict(saved, reused=True)
    followup = tmp_path / "followup.json"
    command(
        "summary", "revision-prepare", *args, "--output", str(followup), "--from-revision", revision
    )
    assert json.loads(followup.read_bytes()) == value

    episode.export()
    handwritten = episode.base.read_bytes() + "原先的手寫筆記\n".encode()
    episode.base.write_bytes(handwritten)
    receipt = json.loads(episode.export(revision=revision))
    note = Path(receipt["path"])
    assert receipt["reused"] is False and note != episode.base
    assert json.loads(episode.export(revision=revision)) == dict(receipt, reused=True)
    text = note.read_text(encoding="utf-8")
    assert f'summary_revision: "{revision}"' in text
    assert "修訂摘要 [[#^seg-1|來源 1]]" in text
    assert "原先的手寫筆記" not in text
    assert episode.base.read_bytes() == handwritten
    assert episode.result.read_bytes() == original and episode.transcript.read_bytes() == transcript

    changed = json.loads(result.read_bytes())
    changed["summary"]["tldr"][0]["text"] = "tampered"
    result.write_text(json.dumps(changed), encoding="utf-8")
    assert "ID does not match" in episode.export(revision=revision, ok=False)
    assert "Invalid summary revision ID" in episode.export(revision="../validated", ok=False)
    assert "differs" in command(*import_args, ok=False)
    assert result.read_text(encoding="utf-8") == json.dumps(changed)
    assert note.read_text(encoding="utf-8") == text


def test_revision_list_paginates_and_reports_corrupt_entries(
    episode: Episode, tmp_path: Path
) -> None:
    common = (
        episode.task_id,
        "--transcript",
        str(episode.transcript),
        "--data-dir",
        str(episode.data_dir),
    )
    args = ("summary", "revision-list", *common)
    base = episode.result.read_bytes()
    revisions = episode.result.parent / "revisions"
    assert json.loads(command(*args)) == {
        "task_id": episode.task_id,
        "revisions": [],
        "next_after": None,
    }
    assert not revisions.exists()
    assert "cursor" in command(*args, "--after", "../escape", ok=False)
    draft = tmp_path / "draft.json"
    value = json.loads(base)["summary"]
    for text in ("edited one", "edited two", "edited three"):
        value["tldr"][0]["text"] = text
        draft.write_text(json.dumps(value), encoding="utf-8")
        command("summary", "revision-import", *common, str(draft))
    first, second, third = sorted(revisions.glob("*.json"))
    second.write_bytes(b'{"private-sentinel":true}')
    fourth = revisions / ("f" * 64 + ".json")
    fourth.symlink_to(first)
    (revisions / "junk.json").write_bytes(b"{}")

    receipt = command(*args, "--limit", "2")
    assert "private-sentinel" not in receipt and "edited one" not in receipt
    assert json.loads(receipt) == {
        "task_id": episode.task_id,
        "revisions": [
            {"revision": first.stem, "state": "validated"},
            {"revision": second.stem, "state": "invalid_result"},
        ],
        "next_after": second.stem,
    }
    assert json.loads(command(*args, "--after", second.stem, "--limit", "2")) == {
        "task_id": episode.task_id,
        "revisions": [
            {"revision": third.stem, "state": "validated"},
            {"revision": fourth.stem, "state": "invalid_result"},
        ],
        "next_after": None,
    }
    assert json.loads(command(*args, "--after", fourth.stem))["revisions"] == []
    assert (
        episode.result.read_bytes() == base and second.read_bytes() == b'{"private-sentinel":true}'
    )


def test_revision_cannot_add_evidence_or_follow_storage_symlink(
    episode: Episode, tmp_path: Path
) -> None:
    # Keep only segment-1 in the original saved result, even though segment-2 exists.
    base = json.loads(episode.result.read_bytes())
    base["summary"] = {
        key: (
            [{"text": "Base", "segment_ids": ["segment-1"]}]
            if key in {"tldr", "executive_summary", "detailed_summary", "key_points"}
            else []
            if isinstance(value, list)
            else value
        )
        for key, value in base["summary"].items()
    }
    base["locations"] = base["locations"][:1]
    episode.result.write_text(json.dumps(base), encoding="utf-8")
    draft = tmp_path / "edit.json"
    value = base["summary"]
    import_args = (
        "summary",
        "revision-import",
        episode.task_id,
        str(draft),
        "--transcript",
        str(episode.transcript),
        "--data-dir",
        str(episode.data_dir),
    )
    value["tldr"][0] = {"text": "Revised", "segment_ids": ["segment-2"]}
    draft.write_text(json.dumps(value), encoding="utf-8")
    assert "outside the original summary evidence" in command(*import_args, ok=False)
    revisions = episode.result.parent / "revisions"
    assert not revisions.exists()
    outside = tmp_path / "outside"
    outside.mkdir()
    revisions.symlink_to(outside, target_is_directory=True)
    value["tldr"][0]["segment_ids"] = ["segment-1"]
    draft.write_text(json.dumps(value), encoding="utf-8")
    assert "real directory" in command(*import_args, ok=False)
    assert not list(outside.iterdir())


@pytest.mark.parametrize("suffix", [b"", "\n我的第一行筆記\n".encode(), b"\n\nhandwritten\n"])
def test_notes_start_at_the_first_line_after_the_heading(episode: Episode, suffix: bytes) -> None:
    episode.export()
    generated = episode.base.read_bytes()
    assert generated.endswith("## 我的筆記\n\n".encode())
    edited = generated[:-2] + suffix
    episode.base.write_bytes(edited)
    assert json.loads(episode.export()) == {"path": str(episode.base), "reused": True}
    assert list(episode.note_dir.iterdir()) == [episode.base]
    assert episode.base.read_bytes() == edited


def test_editing_the_notes_heading_is_a_generated_change(episode: Episode) -> None:
    episode.export()
    generated = episode.base.read_bytes()
    edited = generated.replace("## 我的筆記".encode(), "## 我的筆記（修改）".encode())
    episode.base.write_bytes(edited)
    version = episode.base.with_name(episode.base.stem + "-v2.md")
    assert json.loads(episode.export()) == {"path": str(version), "reused": False}
    assert episode.base.read_bytes() == edited and version.read_bytes() == generated


def test_changed_generated_section_gets_new_version_and_reuses_it(episode: Episode) -> None:
    episode.export()
    generated = episode.base.read_bytes()
    changed = generated.replace("摘要 AI".encode(), "已修改".encode(), 1) + b"hand edits\n"
    episode.base.write_bytes(changed)
    version = episode.base.with_name(episode.base.stem + "-v2.md")
    assert json.loads(episode.export()) == {"path": str(version), "reused": False}
    assert episode.base.read_bytes() == changed and version.read_bytes() == generated
    assert json.loads(episode.export()) == {"path": str(version), "reused": True}
    episode.base.unlink()
    assert json.loads(episode.export()) == {"path": str(version), "reused": True}
    assert not episode.base.exists()


@pytest.mark.parametrize(
    "tamper", ["transcript", "citation", "location", "quote", "task", "missing"]
)
def test_invalid_export_does_not_alter_existing_notes(episode: Episode, tamper: str) -> None:
    episode.export()
    before = episode.base.read_bytes()
    saved = json.loads(episode.result.read_bytes())
    if tamper == "transcript":
        episode.transcript.write_bytes(episode.transcript.read_bytes() + b"\n")
    elif tamper == "missing":
        episode.result.unlink()
    else:
        if tamper == "citation":
            saved["summary"]["tldr"][0]["segment_ids"] = ["missing"]
        elif tamper == "location":
            saved["locations"][0]["start_ms"] += 1
        elif tamper == "quote":
            saved["summary"]["quotes"][0]["quote"] = "not present"
        else:
            saved["summary"]["task_id"] = "task_" + "1" * 32
        episode.result.write_text(json.dumps(saved), encoding="utf-8")
    assert "Export failed:" in episode.export(ok=False)
    assert (
        list(episode.note_dir.iterdir()) == [episode.base] and episode.base.read_bytes() == before
    )


@pytest.mark.parametrize(
    "kind", ["root-symlink", "ancestor-symlink", "traversal", "note-symlink", "fifo"]
)
def test_path_escapes_and_nonregular_notes_are_rejected(
    episode: Episode, tmp_path: Path, kind: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "note.md"
    victim.write_bytes(b"keep")
    root = episode.note_dir
    if kind in ("root-symlink", "ancestor-symlink"):
        root = tmp_path / "alias"
        root.symlink_to(outside, target_is_directory=True)
        if kind == "ancestor-symlink":
            (outside / "nested").mkdir()
            root = root / "nested"
    elif kind == "traversal":
        root /= "../outside"
    elif kind == "note-symlink":
        episode.base.symlink_to(victim)
    else:
        os.mkfifo(episode.base)
    assert "Export failed:" in episode.export(ok=False, root=root)
    assert victim.read_bytes() == b"keep"
    assert not list(outside.rglob("Episode-*.md"))
    assert not list(episode.note_dir.glob("*-v*.md"))


def test_failed_publication_keeps_original_and_cleans_temporary(
    episode: Episode, monkeypatch: pytest.MonkeyPatch
) -> None:
    episode.base.write_bytes(b"handwritten note")

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("private details")

    monkeypatch.setattr(os, "link", fail)
    assert episode.export(ok=False).strip() == "Export failed: Cannot read or write export files"
    assert list(episode.note_dir.iterdir()) == [episode.base]
    assert episode.base.read_bytes() == b"handwritten note"
