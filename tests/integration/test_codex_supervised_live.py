"""Explicitly authorized synthetic-only compatibility test; never use private data."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.summary_cli as summary_cli
from autopodcast.cli import app
from autopodcast.codex_provider import LocalCodex
from autopodcast.map_reduce import map_import, map_prepare
from autopodcast.summary_tasks import prepare


@pytest.mark.live
def test_supervised_codex_on_synthetic_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert os.environ.get("AUTOPODCAST_SYNTHETIC_CONSENT") == "gpt-6-luna:medium:included-only", (
        "Confirm the synthetic fixture, model, effort and billing before running"
    )
    # CliRunner simulates the terminal after the scoped live consent check.
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    fixture = Path(__file__).parent.parent / "fixtures/transcript-v1.json"
    source = tmp_path / "synthetic.json"
    source.write_bytes(fixture.read_bytes())
    data = tmp_path / "data"
    task = prepare(source, data, "zh-TW")
    result = CliRunner().invoke(
        app,
        [
            "summary",
            "codex-map",
            task.task_id,
            "c001",
            "--transcript",
            str(source),
            "--data-dir",
            str(data),
            "--model",
            "gpt-6-luna",
            "--effort",
            "medium",
            "--included-only",
        ],
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    saved = json.loads((task.path / "map-results/c001.json").read_bytes())
    assert saved["summary"]["coverage"]["chunk_ids"] == ["c001"]
    assert saved["locations"] and all(x["segment_id"] == "s0001" for x in saved["locations"])


@pytest.mark.live
def test_supervised_codex_reduce_on_synthetic_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert os.environ.get("AUTOPODCAST_SYNTHETIC_REDUCE_CONSENT") == (
        "transcript-v1:gpt-6-luna:medium:included-only"
    ), "Confirm the synthetic reduce fixture, model, effort and billing before running"
    fixture = Path(__file__).parent.parent / "fixtures/transcript-v1.json"
    source = tmp_path / "synthetic.json"
    source.write_bytes(fixture.read_bytes())
    data = tmp_path / "data"
    task = prepare(source, data, "zh-TW")
    package = map_prepare(task.task_id, source, data, "c001")
    manifest = json.loads((package / "manifest.json").read_bytes())
    identity = {
        key: manifest[key]
        for key in (
            "schema_version",
            "task_id",
            "episode_id",
            "transcript_hash",
            "language",
        )
    }
    point = {"text": "這是本機合成測試資料。", "segment_ids": ["s0001"]}
    map_response = tmp_path / "map-response.json"
    map_response.write_text(
        json.dumps(
            {
                **identity,
                **dict.fromkeys(
                    ("tldr", "executive_summary", "detailed_summary", "key_points"), [point]
                ),
                **dict.fromkeys(
                    (
                        "chapters",
                        "concepts",
                        "claims",
                        "quotes",
                        "references",
                        "critical_analysis",
                        "actionable_insights",
                        "open_questions",
                    ),
                    [],
                ),
                "coverage": {"status": "complete", "chunk_ids": ["c001"]},
            }
        ),
        encoding="utf-8",
    )
    map_import(task.task_id, source, data, "c001", map_response)
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    # Keep the public entry point closed while exercising this exact synthetic request.
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    monkeypatch.setattr(summary_cli, "_reduce_runner", LocalCodex)
    result = CliRunner().invoke(
        app,
        [
            "summary",
            "codex-reduce",
            task.task_id,
            "--transcript",
            str(source),
            "--data-dir",
            str(data),
            "--export-dir",
            str(notes),
            "--model",
            "gpt-6-luna",
            "--effort",
            "medium",
            "--included-only",
        ],
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    receipt = json.loads(result.stdout.splitlines()[-1])
    saved = json.loads((task.path / "validated.json").read_bytes())
    assert saved["summary"]["coverage"]["chunk_ids"] == ["c001"]
    assert saved["locations"] and all(row["segment_id"] == "s0001" for row in saved["locations"])
    assert Path(receipt["note"]).parent == notes and Path(receipt["note"]).is_file()
