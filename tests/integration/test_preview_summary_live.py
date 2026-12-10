"""Separately authorized one-shot live gate for the browser confirmation surface."""

import hashlib
import json
import os
import re
import subprocess
import threading
import wave
from pathlib import Path
from uuid import UUID

import pytest

from autopodcast.codex.codex_provider import CodexCancelled, LocalCodex, Settings, run_direct
from autopodcast.codex.codex_usage import Execution
from autopodcast.episodes import episode
from autopodcast.preview_server import PreviewServer
from autopodcast.speech import transcription
from autopodcast.speech.asr import ASRSegment

_CONSENT = "preview-synthetic-v1:manual-direct-1:gpt-6-luna:medium:{speed}:included-only"
_AUDIO_SHA = "c23c4cc436019491f2bb2d508719bbb15385d58854a91f17bcb2c79ac0a2eb49"
_REQUEST_SHA = "1bb4bbaa391ace7835e478e746bff4ed8fceb380a84d0be35fb6cdbbc079c8d0"
_SCHEMA_SHA = "c9ef9bf3059ad1eedbae0956405b7b6d66cbaca47534f6f47fbc480abc016f23"


def _audio(source: Path) -> None:
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x81" * 48_000)


class _ASR:
    model_id = "synthetic-ui-summary"
    checkpoint_key = "synthetic-ui-summary-1"

    def transcribe(self, pcm: bytes) -> list[ASRSegment]:
        return [ASRSegment(0, len(pcm) // 32, "今天討論 AI Agent 的 reliability。")]


def _fixture_id() -> UUID:
    return UUID(hex="d" * 32)


def _pin_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(episode, "uuid4", _fixture_id)
    monkeypatch.setattr(transcription, "uuid4", _fixture_id)


def test_browser_live_fixture_pins_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_ids(monkeypatch)
    source = tmp_path / "synthetic.wav"
    _audio(source)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == _AUDIO_SHA
    workspace = episode.create_workspace(source, tmp_path / "episode", "x-asr", "zh-TW")
    episode.advance_episode(workspace, lambda _: _ASR())
    seen: list[tuple[str, str]] = []

    def pin(request: bytes, schema: bytes) -> None:
        seen.append((hashlib.sha256(request).hexdigest(), hashlib.sha256(schema).hexdigest()))

    class Forbidden:
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            pytest.fail("Inspecting the pinned fixture must not invoke a provider")

    with episode.episode_summary_target(workspace) as (task, transcript, root):
        with pytest.raises(CodexCancelled):
            run_direct(
                task,
                transcript,
                root,
                Settings("gpt-6-luna", "medium"),
                Forbidden(),
                confirm=lambda _: False,
                included_only=True,
                inspect_request=pin,
            )
    assert seen == [(_REQUEST_SHA, _SCHEMA_SHA)]


@pytest.mark.live
@pytest.mark.parametrize("speed", ["default", "standard"])
def test_supervised_codex_direct_from_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, speed: str
) -> None:
    usage_events = speed == "standard"
    approval = os.environ.get("AUTOPODCAST_SYNTHETIC_BROWSER_APPROVAL", "")
    if not re.fullmatch(r"[0-9a-f]{32}", approval):
        pytest.fail("Supply a fresh per-run synthetic approval ID")
    repo = Path(__file__).resolve().parents[2]
    ledger = repo / "data" / "preview-live-approvals"
    if (repo / "data").is_symlink() or ledger.is_symlink() or not ledger.is_dir():
        pytest.fail("Expected the private repository approval ledger")
    info = ledger.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        pytest.fail("Approval ledger must be private and operator-owned")
    approved = ledger / f"{approval}.approved"
    if approved.is_symlink() or not approved.is_file():
        pytest.fail("No fresh authorization recorded for this approval ID")
    scope = _CONSENT.format(speed=speed)
    if approved.read_text(encoding="utf-8") != f"{approval}\n{scope}\n":
        pytest.fail("Consent does not match the synthetic browser scope")
    home = Path(os.environ.get("CODEX_HOME", ""))
    auth = home / "auth.json"
    if not home.is_absolute() or not home.is_dir() or home.is_symlink():
        pytest.fail("Select the approved Codex home explicitly")
    if not auth.is_file() or auth.is_symlink():
        pytest.fail("Select the approved file-backed ChatGPT home")
    browser_env = {key: os.environ[key] for key in ("PLAYWRIGHT_MODULE", "CHROME_BINARY")}
    browser_env.update(PATH=os.environ["PATH"], HOME=str(tmp_path))
    source = tmp_path / "synthetic.wav"
    _audio(source)
    if hashlib.sha256(source.read_bytes()).hexdigest() != _AUDIO_SHA:
        pytest.fail("Synthetic WAV changed")
    inbox = tmp_path / "imports"
    inbox.mkdir(mode=0o700)
    _pin_ids(monkeypatch)
    attempts = 0
    lock = threading.Lock()
    runner = LocalCodex()

    class OneShot:
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> Execution:
            nonlocal attempts
            with lock:
                if attempts != 0:
                    raise ValueError("Only one provider invocation is authorized")
                if settings != Settings("gpt-6-luna", "medium", usage_events=usage_events):
                    raise ValueError("Settings changed")
                if hashlib.sha256(request).hexdigest() != _REQUEST_SHA:
                    raise ValueError("Exact request changed")
                if hashlib.sha256(schema).hexdigest() != _SCHEMA_SHA:
                    raise ValueError("Output schema changed")
                attempts += 1
            return runner.execute(request, schema, settings)

    script = repo / "tests" / "e2e" / "preview-summary.cjs"
    # Consumption is keyed by the ID in the signed-off scope, not a caller-chosen pathname.
    try:
        with (ledger / f"{approval}.used").open("xb"):
            pass
    except FileExistsError:
        pytest.fail("That approval was already used; do not resend")
    with PreviewServer(
        [],
        0,
        import_dir=inbox,
        backend=lambda _: _ASR(),
        summary_runner=OneShot(),
        summary_usage_events=usage_events,
    ) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            args = ["node", str(script), server.url, str(source)]
            if usage_events:
                args.append("--expect-standard")
            result = subprocess.run(
                args,
                env=browser_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=760,
            )
        finally:
            server.shutdown()
            thread.join()
    assert attempts == 1, f"Provider invocations: {attempts}; inspect before any new attempt"
    [task] = inbox.glob("import-*/summary-tasks/task_*")
    final = json.loads((task / "validated.json").read_bytes())
    assert final["summary"]["coverage"] == {"status": "complete", "chunk_ids": ["c001"]}
    assert final["locations"] and all(
        row["segment_id"] == "segment-1" for row in final["locations"]
    )
    assert (task / "codex-direct-response.json").is_file()
    assert not (task / "maps").exists() and not (task / "reduce").exists()
    [path] = (task / "codex-usage").glob("*.json")
    usage = json.loads(path.read_bytes())
    assert usage["stage"] == "direct" and usage["state"] == "response_received"
    assert usage["requested_speed"] == speed
    tokens = usage["tokens"]
    if usage_events:
        assert tokens is not None, "No completed-turn token counts recorded; do not resend"
        assert tokens["input_tokens"] > 0 and tokens["output_tokens"] > 0
        assert 0 <= tokens["cached_input_tokens"] <= tokens["input_tokens"]
        assert tokens["total_tokens"] == tokens["input_tokens"] + tokens["output_tokens"]
    else:
        assert tokens is None
    assert result.returncode == 0, (
        "One direct call returned a validated result. Browser consumption failed; "
        "recheck the retained result offline and do not resend."
    )
