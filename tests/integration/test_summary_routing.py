"""Supervised workspace routing with synthetic audio and no provider subprocesses."""

import json
import wave
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

import autopodcast.commands.summary_cli as cli
import autopodcast.summaries.direct as direct
from autopodcast.cli import app
from autopodcast.codex.codex_provider import CodexError, Settings
from autopodcast.codex.codex_usage import Stage, UsageAttempt
from autopodcast.episodes.episode import advance_episode, create_workspace
from autopodcast.speech.asr import ASRSegment

_CLOUD = ("--model", "gpt-6-luna", "--effort", "medium", "--included-only")
_EXCERPT = "Synthetic raw evidence."


@pytest.fixture
def prepared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    class FakeASR:
        model_id = "synthetic-routing"
        checkpoint_key = "synthetic-routing-v1"

        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            return [ASRSegment(0, len(pcm) // 32, _EXCERPT)]

    def forbid_provider() -> None:
        pytest.fail("An offline or blocked action must not initialize Codex")

    monkeypatch.setattr(cli, "LocalCodex", forbid_provider)
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)
    source = tmp_path / "source.wav"
    with wave.open(str(source), "wb") as writer:
        writer.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x81" * 16_000)
    workspace = create_workspace(source, tmp_path / "episode", "x-asr", "en")
    advance_episode(workspace, lambda _: FakeASR(), prepare_next=True)
    [task] = (workspace / "summary-tasks").iterdir()
    assert (task / "maps/c001/manifest.json").is_file()  # Local preparation is not a send.
    return workspace, task


def _invoke(*args: str, answer: str = "y\n", code: int = 0) -> Result:
    result = CliRunner().invoke(app, list(args), input=answer)
    assert result.exit_code == code, result.output
    return result


def _step(workspace: Path, *args: str, answer: str = "y\n", code: int = 0) -> Result:
    return _invoke("episode", "summarize-next", str(workspace), *args, answer=answer, code=code)


def _reply(task: Path) -> bytes:
    meta = json.loads((task / "manifest.json").read_bytes())
    return json.dumps(
        {
            **{
                key: meta[key]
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
                    {"text": "The synthetic note.", "segment_ids": ["segment-1"]},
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


def test_fresh_workspace_previews_and_sends_only_one_direct_request(
    prepared: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, task = prepared
    before = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    assert json.loads(_step(workspace).stdout)["next"] == "direct"
    assert {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()} == before
    assert "--included-only" in _step(workspace, *_CLOUD[:-1], code=1).stderr
    assert "--model and --effort" in _step(workspace, "--included-only", code=1).stderr
    with monkeypatch.context() as noninteractive:
        noninteractive.setattr(cli, "_interactive_terminal", lambda: False)
        assert "piped confirmation" in _step(workspace, *_CLOUD, code=1).stderr

    class Fake:
        calls = 0

        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            self.calls += 1
            assert b"not an intermediate map" in request and _EXCERPT.encode() in request
            assert b"MAP SUMMARIES JSONL" not in request
            assert settings == Settings("gpt-6-luna", "medium")
            return _reply(task)

    fake = Fake()
    monkeypatch.setattr(cli, "LocalCodex", lambda: fake)
    assert "Cancelled" in _step(workspace, *_CLOUD, answer="n\n").stdout
    assert not (task / "codex-usage").exists() and fake.calls == 0
    sent = _step(workspace, *_CLOUD)
    assert "stage=direct" in sent.stdout and fake.calls == 1
    assert (task / "validated.json").is_file()
    assert not (task / "map-results").exists() and not (task / "reduce").exists()
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    exported = json.loads(_step(workspace, "--export-dir", str(notes)).stdout)
    assert Path(exported["note"]).is_file() and fake.calls == 1


@pytest.mark.parametrize("policy", ["limit", "disabled", "completed map", "reduce", "reduce-tree"])
def test_one_chunk_can_remain_on_the_map_reduce_route(
    prepared: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    workspace, task = prepared
    if policy == "limit":
        monkeypatch.setattr(direct, "_PACKAGE_LIMIT", 1)
    elif policy == "disabled":
        monkeypatch.setattr(cli, "_CODEX_DIRECT_ENABLED", False)
    elif policy in ("reduce", "reduce-tree"):
        (task / policy).mkdir(mode=0o700)
    else:
        attempt = UsageAttempt(task, "map", "c001", "gpt-6-luna", "medium", "default")
        attempt.finish(succeeded=True, tokens=None)
        response = tmp_path / "map.json"
        response.write_bytes(_reply(task))
        _invoke("summary", "map-import", str(workspace), "c001", str(response), "--workspace")
    assert json.loads(_step(workspace).stdout)["next"] == (
        "reduce" if policy == "completed map" else "map"
    )
    assert not (task / "direct").exists()


@pytest.mark.parametrize("stage", ["map", "reduce", "direct"])
@pytest.mark.parametrize("state", ["started", "failed", "response_received", "malformed"])
def test_unresolved_or_malformed_history_blocks_any_more_sends(
    prepared: tuple[Path, Path], stage: Stage, state: str
) -> None:
    workspace, task = prepared
    attempt = UsageAttempt(
        task, stage, "c001" if stage == "map" else None, "gpt-6-luna", "medium", "default"
    )
    if state == "malformed":
        attempt.path.write_bytes(b"private damaged receipt")
    elif state != "started":
        attempt.finish(succeeded=state == "response_received", tokens=None)
    blocked = _step(workspace, *_CLOUD)
    assert json.loads(blocked.stdout)["next"] == "review_attempt"
    assert "No request sent" in blocked.stderr and "Cloud transfer" not in blocked.output
    assert "private damaged receipt" not in blocked.output
    assert not (task / "direct").exists()


def test_failed_direct_command_stops_later_workspace_dispatch(
    prepared: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, task = prepared

    class Failed:
        calls = 0

        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            self.calls += 1
            raise CodexError("Synthetic failure; delivery unknown")

    fake = Failed()
    monkeypatch.setattr(cli, "LocalCodex", lambda: fake)
    assert "delivery unknown" in _step(workspace, *_CLOUD, code=1).stderr
    assert fake.calls == 1
    assert not (task / "codex-direct-response.json").exists()
    assert json.loads(_step(workspace, *_CLOUD).stdout)["next"] == "review_attempt"
    for command in (("codex-direct",), ("codex-map", "c001"), ("codex-reduce",)):
        name, *args = command
        export = ("--export-dir", str(workspace.parent)) if name == "codex-reduce" else ()
        explicit = _invoke(
            "summary",
            name,
            str(workspace),
            *args,
            "--workspace",
            *_CLOUD,
            *export,
            code=1,
        )
        assert "earlier attempt could be unresolved" in explicit.stderr
        assert "Cloud transfer" not in explicit.output
    assert fake.calls == 1


@pytest.mark.parametrize(
    "filename", ["codex-direct-response.json", f"unvalidated-c001-{'1' * 32}.json"]
)
def test_untrusted_retained_entry_stops_dispatch(
    prepared: tuple[Path, Path], filename: str
) -> None:
    workspace, task = prepared
    (task / filename).symlink_to(task / "manifest.json")
    is_direct = filename == "codex-direct-response.json"
    result = _step(workspace, *_CLOUD, code=0 if is_direct else 1)
    if is_direct:
        assert json.loads(result.stdout)["next"] == "invalid_direct"
    else:
        assert "retained reply is not a regular file" in result.stderr
    assert "Cloud transfer" not in result.output
    assert not (task / "codex-usage").exists()


def test_retained_direct_reply_blocks_and_reports_a_local_import(
    prepared: tuple[Path, Path],
) -> None:
    workspace, task = prepared
    _invoke("summary", "direct-prepare", str(workspace), "--workspace")
    reply = task / "codex-direct-response.json"
    reply.write_bytes(b"private retained response")
    blocked = _step(workspace, *_CLOUD)
    assert json.loads(blocked.stdout)["next"] == "review_direct"
    assert "private retained response" not in blocked.output
    report = json.loads(_invoke("episode", "resume", str(workspace), "--prepare-next").stdout)
    recovery = report["summary"]["recovery"]
    draft = Path(recovery["draft"])
    assert not draft.exists() and "repair_argv" not in recovery
    draft.write_bytes(_reply(task))
    _invoke(*recovery["import_argv"][1:])
    assert reply.read_bytes() == b"private retained response"
    assert json.loads(_step(workspace).stdout)["next"] == "export"
