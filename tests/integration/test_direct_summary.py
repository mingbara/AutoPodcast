"""Offline single-chunk final-summary acceptance. No provider is launched."""

import hashlib
import html
import json
import wave
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import autopodcast.commands.summary_cli as summary_cli
from autopodcast.cli import app
from autopodcast.episodes.episode import advance_episode, create_workspace
from autopodcast.speech.asr import ASRSegment


@pytest.fixture(autouse=True)
def forbid_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden() -> None:
        pytest.fail("Offline direct summary must not initialize a provider")

    monkeypatch.setattr(summary_cli, "LocalCodex", forbidden)


def _call(*args: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def _reply(manifest: dict[str, Any], segment: str, quote: str) -> dict[str, Any]:
    points = [{"text": "Evidence linked to the original transcript.", "segment_ids": [segment]}]
    return {
        **{
            key: manifest[key]
            for key in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
        },
        "coverage": {"status": "complete", "chunk_ids": ["c001"]},
        "tldr": points,
        "executive_summary": points,
        "detailed_summary": points,
        "key_points": points,
        "chapters": [],
        "concepts": [],
        "claims": [],
        "quotes": [{"quote": quote, "segment_ids": [segment]}],
        "references": [],
        "critical_analysis": [],
        "actionable_insights": [],
        "open_questions": [],
    }


def _task(
    tmp_path: Path, *, multi_chunk: bool = False, speaker: str | None = None
) -> tuple[str, Path, Path]:
    source = tmp_path / "transcript.json"
    first = {"id": "s1", "start_ms": 0, "end_ms": 300, "raw_text": "原始語句。", "speaker": speaker}
    segments = [first]
    if multi_chunk:
        segments.extend(
            {
                "id": f"s{index}",
                "start_ms": index * 300,
                "end_ms": (index + 1) * 300,
                "raw_text": "a" * 5000,
            }
            for index in (2, 3)
        )
    source.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "episode_id": "synthetic",
                "transcript_id": "test",
                "asr_model": "fake",
                "segments": segments,
            }
        )
    )
    receipt = json.loads(_call("summary", "prepare", str(source), "--data-dir", str(tmp_path)))
    return str(receipt["task_id"]), source, Path(receipt["package"])


def test_local_workspace_direct_audio_to_note(tmp_path: Path) -> None:
    class ASR:
        model_id = "synthetic-direct"
        checkpoint_key = "synthetic-direct-v1"

        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            return [ASRSegment(0, len(pcm) // 32, "原始語句。 Exact wording.")]

    source = tmp_path / "source.wav"
    with wave.open(str(source), "wb") as writer:
        writer.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x81" * 16_000)
    workspace = create_workspace(source, tmp_path / "episode", "x-asr", "en", title="Local episode")
    report = advance_episode(workspace, lambda _: ASR())
    original = Path(str(report["transcript"])).read_bytes()
    prepare_args = ("summary", "direct-prepare", str(workspace), "--workspace")
    issued = json.loads(_call(*prepare_args))
    assert json.loads(_call(*prepare_args)) == issued
    package = Path(issued["package"])
    assert {p.name for p in package.iterdir()} == {
        "manifest.json",
        "prompt.md",
        "summary.schema.json",
        "transcript.jsonl",
    }
    assert issued["size_bytes"] == sum(p.stat().st_size for p in package.iterdir())
    manifest = json.loads((package / "manifest.json").read_bytes())
    assert manifest["prompt_version"] == "manual-direct-1"
    assert manifest["chunk_ids"] == ["c001"]
    assert manifest["transcript_hash"] == hashlib.sha256(original).hexdigest()
    [row] = map(json.loads, (package / "transcript.jsonl").read_bytes().splitlines())
    assert row["raw_text"] == "原始語句。 Exact wording."
    assert row["chunk_id"] == "c001" and row["segment_id"] == "segment-1"
    assert b"not an intermediate map" in (package / "prompt.md").read_bytes()
    assert "Local episode" not in (package / "manifest.json").read_text()

    response = tmp_path / "reply.json"
    response.write_text(json.dumps(_reply(manifest, "segment-1", "Exact wording.")))
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    imported = json.loads(
        _call(
            "summary",
            "direct-import",
            str(workspace),
            str(response),
            "--workspace",
            "--export-dir",
            str(notes),
        )
    )
    saved = Path(imported["validated"])
    assert saved == package.parent / "validated.json"
    assert json.loads(saved.read_bytes())["locations"] == [
        {"segment_id": "segment-1", "start_ms": 0, "end_ms": 1000}
    ]
    note = Path(imported["note"]).read_text()
    literal = html.unescape(note)
    assert "Local episode" in literal and "Exact wording." in literal and "segment-1" in literal
    assert "[[#^seg-1|來源 1]]" in note
    assert any(
        line.startswith("00:00:00.000–00:00:01.000") and line.endswith(" ^seg-1")
        for line in note.splitlines()
    )
    assert "already exists" in _call(*prepare_args, code=1)
    assert not any((package.parent / name).exists() for name in ("maps", "map-results", "reduce"))
    assert Path(str(report["transcript"])).read_bytes() == original
    status = json.loads(_call("episode", "status", str(workspace)))
    assert status["summary"]["next"] == "export"


def test_direct_import_checks_issued_package_and_response_evidence(tmp_path: Path) -> None:
    task, source, root = _task(tmp_path)
    common = ("--transcript", str(source), "--data-dir", str(tmp_path))
    response = tmp_path / "reply.json"
    manifest = json.loads((root / "manifest.json").read_bytes())
    valid = _reply(manifest, "s1", "原始語句。")
    response.write_text(json.dumps(valid))
    prepare_args = ("summary", "direct-prepare", task, *common)
    import_args = ("summary", "direct-import", task, str(response), *common)
    assert "missing or differs" in _call(*import_args, code=1)
    assert not (root / "direct").exists()
    issued = Path(json.loads(_call(*prepare_args))["package"])
    package_text = issued / "transcript.jsonl"
    old_rows = package_text.read_bytes()
    package_text.write_bytes(old_rows.replace(b"s1", b"s2"))
    assert "differs" in _call(*prepare_args, code=1)
    assert "differs" in _call(*import_args, code=1)
    package_text.write_bytes(old_rows)
    original = source.read_bytes()
    source.write_bytes(original + b"\n")
    assert "Original transcript hash" in _call(*import_args, code=1)
    source.write_bytes(original)
    response.write_bytes(response.read_bytes() + b" " * (512 * 1024))
    assert "within the size limit" in _call(*import_args, code=1)
    assert not (root / "validated.json").exists()
    cases: list[tuple[dict[str, object], str]] = [
        ({"transcript_hash": "0" * 64}, "does not match task"),
        ({"coverage": {"status": "partial", "chunk_ids": ["c001"]}}, "complete coverage"),
        ({"tldr": [{"text": "Invalid evidence", "segment_ids": ["unknown"]}]}, "evidence segment"),
        ({"quotes": [{"quote": "not a verbatim quote", "segment_ids": ["s1"]}]}, "Quote not found"),
    ]
    for change, error in cases:
        response.write_text(json.dumps(valid | change))
        unchanged = response.read_bytes()
        assert error in _call(*import_args, code=1)
        assert response.read_bytes() == unchanged and not (root / "validated.json").exists()
    response.write_text(json.dumps(valid))
    _call(*import_args)
    saved = (root / "validated.json").read_bytes()
    response.write_text(json.dumps(valid | {"quotes": []}))
    assert "already exists" in _call(*import_args, code=1)
    assert (root / "validated.json").read_bytes() == saved


def test_direct_import_keeps_result_when_export_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, source, root = _task(tmp_path)
    common = ("--transcript", str(source), "--data-dir", str(tmp_path))
    manifest = json.loads((root / "manifest.json").read_bytes())
    response = tmp_path / "reply.json"
    response.write_text(json.dumps(_reply(manifest, "s1", "原始語句。")))
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    _call("summary", "direct-prepare", task, *common)

    def fail_export(*args: object, **kwargs: object) -> None:
        raise OSError("synthetic export failure")

    monkeypatch.setattr(summary_cli, "export_note", fail_export)
    output = _call(
        "summary",
        "direct-import",
        task,
        str(response),
        *common,
        "--export-dir",
        str(notes),
        code=1,
    )
    assert "Summary saved; note export failed" in output
    saved = root / "validated.json"
    before = saved.read_bytes()
    assert not list(notes.iterdir())
    response.unlink()
    receipt = json.loads(_call("export", task, *common, "--export-dir", str(notes)))
    assert "原始語句。" in Path(receipt["path"]).read_text()
    assert saved.read_bytes() == before


@pytest.mark.parametrize("reason", ["multiple chunks", "package size"])
def test_direct_rejects_ineligible_tasks(tmp_path: Path, reason: str) -> None:
    task, source, root = _task(
        tmp_path,
        multi_chunk=reason == "multiple chunks",
        speaker="L" * (512 * 1024) if reason == "package size" else None,
    )
    common = ("--transcript", str(source), "--data-dir", str(tmp_path))
    expected = (
        "exactly one chunk" if reason == "multiple chunks" else "package exceeds the size limit"
    )
    assert expected in _call("summary", "direct-prepare", task, *common, code=1)
    assert expected in _call("summary", "direct-import", task, "unused.json", *common, code=1)
    assert not (root / "direct").exists() and not (root / "validated.json").exists()
    if reason == "multiple chunks":
        assert Path(
            json.loads(_call("summary", "map-prepare", task, "c001", *common))["package"]
        ).is_dir()
