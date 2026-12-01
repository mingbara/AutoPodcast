"""Synthetic offline tests for the single-map cloud consent boundary."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.summary_cli as summary_cli
from autopodcast.cli import app
from autopodcast.codex_provider import CodexError, LocalCodex, Settings, run_map
from autopodcast.summary_tasks import prepare


@pytest.fixture
def task(tmp_path: Path) -> tuple[Path, Path, str]:
    source = tmp_path / "transcript.json"
    source.write_bytes((Path(__file__).parent / "fixtures/transcript-v1.json").read_bytes())
    data = tmp_path / "data"
    result = prepare(source, data, "zh-TW")
    return source, data, result.task_id


class FakeRunner:
    def __init__(self, response: bytes = b"{}", error: bool = False) -> None:
        self.response, self.error = response, error
        self.calls = 0

    def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
        self.calls += 1
        assert b"c001" in request and b"s0001" in request
        assert b"$defs" in schema
        assert settings == Settings("gpt-6-luna", "medium")
        if self.error:
            raise CodexError("Simulated provider failure")
        return self.response


def response(task: tuple[Path, Path, str]) -> bytes:
    source, data, task_id = task
    manifest = json.loads((data / "summary-tasks" / task_id / "manifest.json").read_bytes())
    point = {"text": "合成摘要", "segment_ids": ["s0001"]}
    value = {
        key: manifest[key]
        for key in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
    }
    value.update(
        coverage={"status": "complete", "chunk_ids": ["c001"]},
        tldr=[point],
        executive_summary=[point],
        detailed_summary=[point],
        key_points=[point],
        chapters=[],
        concepts=[],
        claims=[],
        quotes=[{"quote": "AI Agent", "segment_ids": ["s0001"]}],
        references=[],
        critical_analysis=[],
        actionable_insights=[],
        open_questions=[],
    )
    assert source.exists()
    return json.dumps(value, ensure_ascii=False).encode()


def test_live_provider_is_fail_closed() -> None:
    with pytest.raises(CodexError, match="disabled pending isolation"):
        LocalCodex().execute(b"synthetic", b"{}", Settings("gpt-6-luna", "medium"))


def test_without_scoped_consent_never_calls_runner(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    runner = FakeRunner()
    for consent, included in ((False, False), (False, True), (True, False)):
        with pytest.raises(CodexError, match="required"):
            run_map(
                task_id,
                "c001",
                source,
                data,
                Settings("gpt-6-luna", "medium"),
                runner,
                consent=consent,
                included_only=included,
            )
    assert runner.calls == 0
    assert not (data / "summary-tasks" / task_id / "maps").exists()


def test_fake_success_publishes_one_validated_map(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    before = source.read_bytes()
    runner = FakeRunner(response(task))
    path = run_map(
        task_id,
        "c001",
        source,
        data,
        Settings("gpt-6-luna", "medium"),
        runner,
        consent=True,
        included_only=True,
    )
    saved = json.loads(path.read_bytes())
    assert runner.calls == 1 and saved["locations"][0]["segment_id"] == "s0001"
    assert source.read_bytes() == before
    with pytest.raises(CodexError, match="already exists"):
        run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            consent=True,
            included_only=True,
        )
    assert runner.calls == 1


def test_metadata_heavy_chunk_can_reach_runner(tmp_path: Path) -> None:
    source = tmp_path / "transcript.json"
    fixture = json.loads((Path(__file__).parent / "fixtures/transcript-v1.json").read_bytes())
    first = fixture["segments"][0]
    fixture["segments"] = [
        dict(first, id=f"s{i:04d}", raw_text="AI Agent" if i == 1 else "", start_ms=i, end_ms=i + 1)
        for i in range(1, 3501)
    ]
    source.write_text(json.dumps(fixture))
    data = tmp_path / "data"
    prepared = prepare(source, data, "zh-TW")
    task = (source, data, prepared.task_id)
    runner = FakeRunner(response(task))
    run_map(
        prepared.task_id,
        "c001",
        source,
        data,
        Settings("gpt-6-luna", "medium"),
        runner,
        consent=True,
        included_only=True,
    )
    chunk = data / "summary-tasks" / prepared.task_id / "maps/c001/transcript.jsonl"
    assert chunk.stat().st_size > 256 * 1024
    assert runner.calls == 1


@pytest.mark.parametrize("kind", ["invalid", "oversized", "failure", "wrong-quote"])
def test_fake_failure_does_not_publish(task: tuple[Path, Path, str], kind: str) -> None:
    source, data, task_id = task
    payload = response(task)
    if kind == "wrong-quote":
        value = json.loads(payload)
        value["quotes"][0]["quote"] = "not in transcript"
        payload = json.dumps(value).encode()
    elif kind == "invalid":
        payload = b"{}"
    elif kind == "oversized":
        payload = b"x" * (512 * 1024 + 1)
    runner = FakeRunner(payload, error=kind == "failure")
    with pytest.raises(ValueError):
        run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            consent=True,
            included_only=True,
        )
    assert runner.calls == 1
    assert not (data / "summary-tasks" / task_id / "map-results/c001.json").exists()


def test_cli_live_provider_stays_disabled(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    args = [
        "summary",
        "codex-map",
        task_id,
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
    ]
    result = CliRunner().invoke(app, args, input="y\n")
    assert result.exit_code == 1 and "disabled" in result.output
    assert not (data / "summary-tasks" / task_id / "map-results/c001.json").exists()


def test_cli_requires_billing_confirmation_and_interactive_consent(
    task: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, data, task_id = task
    runner = FakeRunner(response(task))
    monkeypatch.setattr(summary_cli, "LocalCodex", lambda: runner)
    args = [
        "summary",
        "codex-map",
        task_id,
        "c001",
        "--transcript",
        str(source),
        "--data-dir",
        str(data),
        "--model",
        "gpt-6-luna",
        "--effort",
        "medium",
    ]
    first = CliRunner().invoke(app, args)
    assert first.exit_code == 1 and runner.calls == 0
    second = CliRunner().invoke(app, [*args, "--included-only"], input="n\n")
    assert second.exit_code == 0 and runner.calls == 0 and "Cancelled" in second.output
    third = CliRunner().invoke(app, [*args, "--included-only"], input="y\n")
    assert third.exit_code == 0, third.output
    assert runner.calls == 1 and "gpt-6-luna" in third.output and "medium" in third.output
    assert "今天討論" not in third.output
