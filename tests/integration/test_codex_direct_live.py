"""Separate opt-in live gate for the staged direct-summary path; synthetic data only."""

import hashlib
import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.commands.summary_cli as summary_cli
from autopodcast.cli import app
from autopodcast.codex.codex_provider import LocalCodex, Settings
from autopodcast.codex.codex_usage import Execution
from autopodcast.summaries.summary_tasks import _prepare_task


@pytest.mark.live
def test_supervised_codex_direct_on_synthetic_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert os.environ.get("AUTOPODCAST_SYNTHETIC_DIRECT_CONSENT") == (
        "transcript-v1:manual-direct-1:gpt-6-luna:medium:default:included-only"
    ), "Confirm the exact synthetic direct request, model, effort, speed and billing first"
    fixture = Path(__file__).parents[1] / "fixtures/transcript-v1.json"
    source = tmp_path / "synthetic.json"
    payload = fixture.read_bytes()
    assert hashlib.sha256(payload).hexdigest() == (
        "f7b5c2d6eff18d87a404820f3efc8584ce69a630feb7dd715fdb0cd7dfcf40e5"
    ), "Fixture changed; do not send without new review and authorization"
    source.write_bytes(payload)
    store = tmp_path / "data"
    task = _prepare_task(source, store, "zh-TW", "task_" + "d" * 32)
    execute = LocalCodex.execute
    attempts = 0

    def checked_execute(
        runner: LocalCodex, request: bytes, schema: bytes, settings: Settings
    ) -> Execution:
        nonlocal attempts
        assert attempts == 0, "Only one synthetic request is authorized"
        assert settings == Settings("gpt-6-luna", "medium")
        assert hashlib.sha256(request).hexdigest() == (
            "49ee3ea1b1f7c3cb6c0aa291ef85eb8c7abffbff845b20fea028596913072f4e"
        ), "Exact request changed; do not send"
        assert hashlib.sha256(schema).hexdigest() == (
            "c9ef9bf3059ad1eedbae0956405b7b6d66cbaca47534f6f47fbc480abc016f23"
        ), "Output schema changed; do not send"
        attempts += 1
        return execute(runner, request, schema, settings)

    monkeypatch.setattr(LocalCodex, "execute", checked_execute)
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    # Only the separately authorized live test bypasses the release switch and simulates a TTY.
    monkeypatch.setattr(summary_cli, "_CODEX_DIRECT_ENABLED", True)
    monkeypatch.setattr(summary_cli, "_CODEX_USAGE_EVENTS", False)
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    result = CliRunner().invoke(
        app,
        [
            "summary",
            "codex-direct",
            task.task_id,
            "--transcript",
            str(source),
            "--data-dir",
            str(store),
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
    assert result.exit_code == 0 and attempts == 1, result.output
    receipt = json.loads(result.stdout.splitlines()[-1])
    final = json.loads((task.path / "validated.json").read_bytes())
    assert final["summary"]["coverage"] == {"status": "complete", "chunk_ids": ["c001"]}
    assert final["locations"] and all(row["segment_id"] == "s0001" for row in final["locations"])
    assert Path(receipt["note"]).parent == notes and Path(receipt["note"]).is_file()
    assert (task.path / "codex-direct-response.json").is_file()
    assert not (task.path / "maps").exists() and not (task.path / "reduce").exists()
    [path] = (task.path / "codex-usage").glob("*.json")
    usage = json.loads(path.read_bytes())
    assert usage["stage"] == "direct" and usage["state"] == "response_received"
    assert usage["requested_speed"] == "default" and usage["tokens"] is None
