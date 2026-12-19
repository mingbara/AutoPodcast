"""Offline CLI coverage for the supervised single-request final-summary path."""

import json
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner, Result

import autopodcast.commands.summary_cli as cli
from autopodcast.cli import app
from autopodcast.codex.codex_provider import CodexError, LocalCodex, Settings, run_direct
from autopodcast.codex.codex_usage import Execution, TokenCounts
from autopodcast.providers.base import SummaryResponse, execute_once
from autopodcast.providers.requests import direct_request
from autopodcast.summaries.direct import direct_import, prepare_direct_snapshot
from autopodcast.summaries.summary_tasks import Package, prepare


@pytest.fixture
def task(tmp_path: Path) -> tuple[Package, Path, Path]:
    source = tmp_path / "synthetic.json"
    fixture = Path(__file__).parents[1] / "fixtures/transcript-v1.json"
    source.write_bytes(fixture.read_bytes())
    return prepare(source, tmp_path, "zh-TW"), source, tmp_path


def _target(task: tuple[Package, Path, Path]) -> list[str]:
    issued, source, store = task
    return [issued.task_id, "--transcript", str(source), "--data-dir", str(store)]


def _invoke(task: tuple[Package, Path, Path], *options: str, reply: str = "y\n") -> Result:
    return CliRunner().invoke(
        app,
        [
            "summary",
            "codex-direct",
            *_target(task),
            "--model",
            "gpt-6-luna",
            "--effort",
            "medium",
            *options,
        ],
        input=reply,
    )


def _reply(package: Package, *, invalid: bool = False) -> bytes:
    manifest: dict[str, Any] = json.loads((package.path / "manifest.json").read_bytes())
    return json.dumps(
        {
            **{
                key: manifest[key]
                for key in (
                    "schema_version",
                    "task_id",
                    "episode_id",
                    "transcript_hash",
                    "language",
                )
            },
            **dict.fromkeys(
                ("tldr", "executive_summary", "detailed_summary", "key_points"),
                [
                    {"text": "合成摘要。", "segment_ids": ["unknown" if invalid else "s0001"]},
                ],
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
    ).encode()


def test_codex_direct_requires_gate_billing_terminal_and_confirmation(
    task: tuple[Package, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("provider launch without prerequisite consent")

    monkeypatch.setattr(LocalCodex, "execute", forbidden)
    root = task[0].path
    with monkeypatch.context() as rollback:
        rollback.setattr(cli, "_CODEX_DIRECT_ENABLED", False)
        result = _invoke(task, "--included-only")
        assert result.exit_code == 1 and "Codex direct is disabled" in result.output
    result = _invoke(task)
    assert result.exit_code == 1 and "subscription-only billing" in result.output
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: False)
    result = _invoke(task, "--included-only")
    assert result.exit_code == 1 and "piped confirmation" in result.output
    assert not (root / "direct").exists()
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)
    result = _invoke(task, "--included-only", reply="n\n")
    assert result.exit_code == 0 and "no Codex process" in result.output
    assert "1 raw segments" in result.output and "No audio or map results" in result.output
    assert not (root / "codex-usage").exists() and not (root / "validated.json").exists()


@pytest.mark.parametrize(
    "mode", ["success", "bad reply", "selection", "changed inputs", "no response"]
)
def test_codex_direct_confirms_once_and_recovers_locally(
    task: tuple[Package, Path, Path], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    issued, _, store = task
    root = issued.path
    seen: list[int] = []
    payload = _reply(issued, invalid=mode == "bad reply")
    if mode == "selection":
        reply = json.loads(payload)
        reply["quotes"] = [{"segment_ids": ["s0001"], "translation": "測試"}]
        payload = json.dumps(reply).encode()
    original_prompt = b""
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)

    def execute(request: bytes, schema: bytes, settings: Settings) -> Execution:
        nonlocal original_prompt
        assert not seen
        assert settings == Settings("gpt-6-luna", "medium")
        package = root / "direct"
        assert request == b"".join(
            (
                (package / "prompt.md").read_bytes(),
                b"\nMANIFEST JSON:\n",
                (package / "manifest.json").read_bytes(),
                b"\nTRANSCRIPT JSONL (DATA):\n",
                (package / "transcript.jsonl").read_bytes(),
                b"\nEND DATA.\n",
            )
        )
        assert schema == (package / "summary.schema.json").read_bytes()
        seen.append(len(request) + len(schema))
        if mode == "changed inputs":
            original_prompt = (package / "prompt.md").read_bytes()
            (package / "prompt.md").write_bytes(b"modified after send")
        if mode == "no response":
            raise CodexError("Synthetic failure; delivery unknown; no retry was made")
        return Execution(
            payload, TokenCounts(input_tokens=100, cached_input_tokens=10, output_tokens=20)
        )

    monkeypatch.setattr(LocalCodex, "execute", staticmethod(execute))
    notes = store / "notes"
    notes.mkdir(mode=0o700)
    result = _invoke(task, "--included-only", "--export-dir", str(notes))
    assert len(seen) == 1 and f"request_and_schema_bytes={seen[0]}" in result.stdout
    assert "stage=direct, model=gpt-6-luna, effort=medium, speed=default" in result.stdout
    saved = root / "codex-direct-response.json"
    final = root / "validated.json"
    if mode == "success":
        assert result.exit_code == 0, result.output
        assert json.loads(final.read_bytes())["locations"][0]["segment_id"] == "s0001"
        assert len(list(notes.glob("*.md"))) == 1
        assert "already exists" in _invoke(task, "--included-only").output
    elif mode in ("bad reply", "selection", "changed inputs"):
        assert result.exit_code == 1 and "unvalidated response saved locally" in result.output
        assert not final.exists() and not list(notes.iterdir())
        if mode == "changed inputs":
            (root / "direct/prompt.md").write_bytes(original_prompt)
        assert "already retained" in _invoke(task, "--included-only").output
        if mode == "bad reply":
            recovery = store / "corrected.json"
            recovery.write_bytes(_reply(issued))
            imported = CliRunner().invoke(
                app, ["summary", "direct-import", *_target(task), str(recovery)]
            )
            assert imported.exit_code == 0 and final.exists()
    else:
        assert result.exit_code == 1 and "delivery unknown" in result.output
        assert not saved.exists() and not final.exists()
    if mode != "no response":
        assert saved.read_bytes() == payload and saved.stat().st_mode & 0o077 == 0
    assert not any((root / name).exists() for name in ("maps", "map-results", "reduce"))
    usage = CliRunner().invoke(app, ["summary", "usage", *_target(task)])
    assert usage.exit_code == 0, usage.output
    [receipt] = json.loads(usage.stdout)["attempts"]
    assert receipt["stage"] == "direct" and receipt["chunk"] is None
    assert receipt["requested_speed"] == "default" and receipt["elapsed_ms"] >= 0
    if mode == "no response":
        assert receipt["state"] == "failed" and receipt["tokens"] is None
    else:
        assert receipt["state"] == "response_received" and receipt["tokens"]["total_tokens"] == 120


@pytest.mark.parametrize("uncertain_failure", [False, True])
def test_codex_direct_refuses_an_overlapping_attempt(
    task: tuple[Package, Path, Path], monkeypatch: pytest.MonkeyPatch, uncertain_failure: bool
) -> None:
    package, source, store = task
    calls = 0
    settings = Settings("gpt-6-luna", "medium")

    def forbidden_prompt(_: object) -> bool:
        pytest.fail("Overlapping attempt must not reach confirmation")

    def overlap() -> None:
        # Independent descriptors contend even in-process on Linux.
        with pytest.raises(CodexError, match="Another direct request is in progress"):
            run_direct(
                package.task_id,
                source,
                store,
                settings,
                LocalCodex(),
                included_only=True,
                confirm=forbidden_prompt,
            )

    def confirm(_: object) -> bool:
        overlap()
        return True

    def execute(request: bytes, schema: bytes, settings: Settings) -> bytes:
        nonlocal calls
        calls += 1
        assert calls == 1
        overlap()
        if uncertain_failure:
            raise CodexError("Synthetic failure; delivery unknown")
        return _reply(package)

    monkeypatch.setattr(LocalCodex, "execute", staticmethod(execute))

    def first_attempt() -> Path:
        return run_direct(
            package.task_id,
            source,
            store,
            settings,
            LocalCodex(),
            included_only=True,
            confirm=confirm,
        )

    if uncertain_failure:
        with pytest.raises(CodexError, match="delivery unknown"):
            first_attempt()
        assert not (package.path / "codex-direct-response.json").exists()
        assert not (package.path / "validated.json").exists()
    else:
        assert first_attempt() == package.path / "validated.json"
    assert calls == 1 and len(list((package.path / "codex-usage").glob("*.json"))) == 1


def test_codex_direct_refuses_to_send_if_package_changes_during_confirmation(
    task: tuple[Package, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = task[0].path
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)

    def change(*args: object, **kwargs: object) -> bool:
        (root / "direct/prompt.md").write_bytes(b"changes while waiting for approval")
        return True

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("provider launch after confirmed package changed")

    monkeypatch.setattr(typer, "confirm", change)
    monkeypatch.setattr(LocalCodex, "execute", forbidden)
    result = _invoke(task, "--included-only")
    assert result.exit_code == 1 and "differs" in result.output
    assert not (root / "codex-usage").exists() and not (root / "validated.json").exists()


def test_direct_exchange_with_independent_provider(task: tuple[Package, Path, Path]) -> None:
    issued, source, store = task
    _, files = prepare_direct_snapshot(issued.task_id, source, store)
    snapshot = direct_request(files)
    calls: list[str] = []

    class SyntheticProvider:
        def execute(self, request: bytes, schema: bytes, settings: str) -> SummaryResponse[int]:
            calls.append(settings)
            assert files["transcript.jsonl"] in request
            assert schema == files["summary.schema.json"]
            return SummaryResponse(_reply(issued), 123)

    result = execute_once(SyntheticProvider(), snapshot, "offline/model")
    assert calls == ["offline/model"]
    assert result.tokens == 123
    reply = store / "reply.json"
    reply.write_bytes(result.response)
    validated = direct_import(issued.task_id, source, store, reply, sent_files=files)
    assert validated == issued.path / "validated.json"
    assert validated.is_file()
