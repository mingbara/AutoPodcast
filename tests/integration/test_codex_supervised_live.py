"""Explicitly authorized synthetic-only compatibility test; never use private data."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.summary_cli as summary_cli
from autopodcast.cli import app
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
