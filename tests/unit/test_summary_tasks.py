"""Offline black-box manual exchange with synthetic bilingual data."""

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import pytest
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.summaries.summary import Summary


def call(*args: str, ok: bool = True) -> str:
    result = CliRunner().invoke(app, ["summary", *args])
    assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
    return result.output


def write_json(path: Path, obj: object) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


@dataclass
class Task:
    transcript: Path
    original: bytes
    store: Path
    task_id: str
    package: Path
    response: Path
    summary: dict[str, Any]

    def run_import(self, *, ok: bool = True) -> str:
        return call(
            "import",
            self.task_id,
            str(self.response),
            "--transcript",
            str(self.transcript),
            "--data-dir",
            str(self.store),
            ok=ok,
        )


@pytest.fixture
def task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Task:
    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail("manual exchange launched a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    src = tmp_path / "transcript.json"
    transcript = json.loads(
        (Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes()
    )
    transcript["segments"][0].update(
        raw_text="我們聊 Cafe\u0301   AI。", cleaned_text="not evidence"
    )
    transcript["segments"].append(
        {"id": "s0002", "start_ms": 9000, "end_ms": 10000, "raw_text": "Other segment."}
    )
    write_json(src, transcript)
    original = src.read_bytes()
    store = tmp_path / "data"
    receipt = json.loads(call("prepare", str(src), "--data-dir", str(store)))
    package = Path(receipt["package"])
    assert package.stat().st_mode & 0o077 == 0
    assert {p.name for p in package.iterdir()} == {
        "manifest.json",
        "summary.schema.json",
        "prompt.md",
        "transcript.jsonl",
    }
    assert receipt["size_bytes"] == sum(p.stat().st_size for p in package.iterdir())
    manifest = json.loads((package / "manifest.json").read_bytes())
    assert manifest["transcript_hash"] == hashlib.sha256(original).hexdigest()
    assert (manifest["schema_version"], manifest["prompt_version"]) == ("2.0", "manual-2")
    assert manifest["transcript_id"] == "tr_001" and manifest["chunk_ids"] == ["c001"]
    assert json.loads((package / "summary.schema.json").read_bytes()) == Summary.model_json_schema()
    rows = [json.loads(line) for line in (package / "transcript.jsonl").read_bytes().splitlines()]
    assert (
        rows[0]["raw_text"] == transcript["segments"][0]["raw_text"]
        and "cleaned_text" not in rows[0]
    )
    assert [r["segment_id"] for r in rows] == ["s0001", "s0002"]
    summary = {
        k: manifest[k]
        for k in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
    }
    summary.update(
        coverage={"status": "complete", "chunk_ids": ["c001"]},
        tldr=[{"text": "討論 AI", "segment_ids": ["s0001"]}],
        executive_summary=[{"text": "摘要", "segment_ids": ["s0001"]}],
        detailed_summary=[
            {"text": "先談 AI", "segment_ids": ["s0001"]},
            {"text": "然後轉到下一段", "segment_ids": ["s0002"]},
        ],
        chapters=[],
        key_points=[{"text": "討論 AI", "segment_ids": ["s0001"]}],
        concepts=[],
        claims=[],
        quotes=[{"quote": "Café AI", "segment_ids": ["s0001"]}],
        references=[],
        critical_analysis=[],
        actionable_insights=[],
        open_questions=[],
    )
    response = tmp_path / "response.json"
    write_json(response, summary)
    return Task(src, original, store, receipt["task_id"], package, response, summary)


def test_manual_round_trip_and_no_overwrite(task: Task) -> None:
    output = Path(json.loads(task.run_import())["validated"])
    result = json.loads(output.read_bytes())
    assert result == {
        "summary": task.summary,
        "locations": [
            {"segment_id": "s0001", "start_ms": 1500, "end_ms": 8200},
            {"segment_id": "s0002", "start_ms": 9000, "end_ms": 10000},
        ],
    }
    assert task.transcript.read_bytes() == task.original
    task.summary["tldr"][0]["text"] = "another response"
    write_json(task.response, task.summary)
    assert "already exists" in task.run_import(ok=False)
    assert json.loads(output.read_bytes()) == result


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("schema_version", "1.0"),
        ("episode_id", "ep_002"),
        ("task_id", "task_" + "1" * 32),
        ("transcript_hash", "a" * 64),
        ("language", "en"),
        ("coverage", {"status": "partial", "chunk_ids": ["c001"]}),
        ("coverage", {"status": "complete", "chunk_ids": ["c002"]}),
        ("coverage", {"status": "complete", "chunk_ids": ["c001", "c001"]}),
        (
            "claims",
            [
                {
                    "speaker": None,
                    "claim": "secret",
                    "verification_status": "speaker_claim",
                    "evidence_segment_ids": ["made-up"],
                }
            ],
        ),
        ("references", ["secret"]),
        ("key_points", []),
        ("quotes", [{"quote": "secret", "segment_ids": ["s0001"]}]),
        ("quotes", [{"quote": "not evidence", "segment_ids": ["s0001"]}]),
        ("quotes", [{"quote": "Other segment.", "segment_ids": ["s0001"]}]),
        ("quotes", [{"quote": "Café AI", "segment_ids": ["s0001"], "start_ms": 9}]),
    ],
)
def test_bad_responses_publish_nothing(task: Task, field: str, bad: object) -> None:
    task.summary[field] = bad
    write_json(task.response, task.summary)
    msg = task.run_import(ok=False)
    assert "secret" not in msg
    assert not (task.package / "validated.json").exists()
    assert task.transcript.read_bytes() == task.original


@pytest.mark.parametrize("data", [b"{", b"\xff", b"[" * 2000, b" " * (512 * 1024 + 1)])
def test_invalid_input_is_bounded(task: Task, data: bytes) -> None:
    task.response.write_bytes(data)
    task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()


@pytest.mark.parametrize("section", ["tldr", "executive_summary", "detailed_summary"])
@pytest.mark.parametrize(
    "bad",
    [
        "claim [s9999]",
        [],
        [{"text": "claim [s0001]"}],
        [{"text": "claim", "segment_ids": []}],
        [
            {"text": "valid", "segment_ids": ["s0001"]},
            {"text": "invalid", "segment_ids": ["s9999"]},
        ],
        [{"text": "duplicate", "segment_ids": ["s0001", "s0001"]}],
    ],
)
def test_each_core_paragraph_requires_resolvable_evidence(
    task: Task, section: str, bad: object
) -> None:
    task.summary[section] = bad  # key_points still has a valid citation
    write_json(task.response, task.summary)
    assert "Summary task failed:" in task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()


def test_legacy_manifest_is_rejected_without_rewriting(task: Task) -> None:
    path = task.package / "manifest.json"
    m = json.loads(path.read_bytes())
    m.update(schema_version="1.0", prompt_version="manual-1")
    write_json(path, m)
    before = path.read_bytes()
    assert "unsupported schema" in task.run_import(ok=False)
    assert path.read_bytes() == before
    assert not (task.package / "validated.json").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("raw_text", "sensitive\ud800"),
        ("speaker", "sensitive\udfff"),
        ("words", [{"sensitive\ud800": 1}]),
        ("words", [{"nested": ["sensitive\ud800"]}]),
    ],
)
def test_prepare_rejects_unpaired_surrogates(tmp_path: Path, field: str, value: object) -> None:
    source = json.loads((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    source["segments"][0][field] = value
    src = tmp_path / "source.json"
    src.write_bytes(json.dumps(source, ensure_ascii=True).encode("ascii"))
    store = tmp_path / "data"
    assert call("prepare", str(src), "--data-dir", str(store), ok=False).strip() == (
        "Summary task failed: Invalid Unicode in Transcript JSON"
    )
    assert not store.exists()


def test_import_rejects_unpaired_surrogates(task: Task) -> None:
    task.summary["tldr"][0]["text"] = "sensitive\ud800"
    task.response.write_bytes(json.dumps(task.summary, ensure_ascii=True).encode("ascii"))
    assert (
        task.run_import(ok=False).strip() == "Summary task failed: Invalid Unicode in Summary JSON"
    )
    assert not (task.package / "validated.json").exists()


def test_prepare_retains_escaped_astral_character_and_literal_escape(tmp_path: Path) -> None:
    source = json.loads((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    text = "🎙️ and literal " + r"\ud800"
    source["segments"][0]["raw_text"] = text
    src = tmp_path / "source.json"
    src.write_bytes(json.dumps(source, ensure_ascii=True).encode("ascii"))
    receipt = json.loads(call("prepare", str(src), "--data-dir", str(tmp_path / "data")))
    row = json.loads((Path(receipt["package"]) / "transcript.jsonl").read_bytes())
    assert row["raw_text"] == text


def test_ambiguous_duplicate_keys_rejected(task: Task) -> None:
    task.response.write_bytes(b'{"tldr":[],' + task.response.read_bytes()[1:])
    task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()


def test_original_bytes_must_match(task: Task) -> None:
    task.transcript.write_bytes(task.original + b"\n")
    assert "hash" in task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()


def test_symlinks_and_task_path_rejected(task: Task) -> None:
    task.response.unlink()
    task.response.symlink_to(task.transcript)
    task.run_import(ok=False)
    task.task_id = "../other"
    assert "Invalid task ID" in task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()


def test_multiple_chunks_must_all_be_accounted_for(task: Task) -> None:
    tr = json.loads(task.original)
    tr["segments"][0]["raw_text"] += "語" * 2640
    tr["segments"][1]["raw_text"] += "x" * 500
    write_json(task.transcript, tr)
    receipt = json.loads(call("prepare", str(task.transcript), "--data-dir", str(task.store)))
    task.task_id = receipt["task_id"]
    task.package = Path(receipt["package"])
    manifest = json.loads((task.package / "manifest.json").read_bytes())
    assert manifest["chunk_ids"] == ["c001", "c002"]
    task.summary.update(task_id=task.task_id, transcript_hash=manifest["transcript_hash"])
    write_json(task.response, task.summary)
    assert "coverage" in task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()
    task.summary["coverage"]["chunk_ids"].append("c002")
    write_json(task.response, task.summary)
    task.run_import()


def test_fifo_rejected_without_waiting_for_writer(task: Task) -> None:
    task.response.unlink()
    os.mkfifo(task.response)
    task.run_import(ok=False)
    assert not (task.package / "validated.json").exists()
