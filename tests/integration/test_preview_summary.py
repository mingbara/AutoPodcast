"""Offline browser confirmation boundary using synthetic workspaces and an injected runner."""

import hashlib
import json
import threading
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import httpx2
import pytest
from typer.testing import CliRunner

import autopodcast.cli as cli
import autopodcast.codex.codex_provider as provider
import autopodcast.preview_summary as browser_summary
from autopodcast.cli import app
from autopodcast.codex.codex_provider import CodexError, Runner, Settings
from autopodcast.codex.codex_usage import Execution, TokenCounts
from autopodcast.episodes.episode import _workspace_lock, advance_episode, create_workspace
from autopodcast.episodes.gateway_summary import PreviewGateway
from autopodcast.preview_server import PreviewServer
from autopodcast.providers.cliproxy import URL
from autopodcast.providers.gateway import GatewaySettings
from autopodcast.speech.asr import ASRSegment


def synthetic(root: Path, *, multi: bool = False) -> Path:
    """Generate a complete transcript but no summaries, without a model or provider."""

    class ASR:
        model_id = "synthetic-preview-summary"
        checkpoint_key = "synthetic-preview-summary-v1"

        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            text = "Synthetic evidence <script>." + (" x" * 2200 if multi else "")
            return [ASRSegment(0, len(pcm) // 32, text)]

    source = root.parent / "synthetic.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x81" * 16_000 * (21 if multi else 1))
    name = "import-" + hashlib.sha256(source.read_bytes()).hexdigest()
    workspace = create_workspace(source, root / name, "x-asr", "en", title="Synthetic preview")
    advance_episode(workspace, lambda _: ASR())
    return workspace


class Fake:
    def __init__(self, workspace: Path, *, usage_events: bool = False) -> None:
        self.task = next((workspace / "summary-tasks").iterdir())
        self.calls: list[str] = []
        self.usage_events = usage_events

    def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes | Execution:
        assert settings == Settings("gpt-6-luna", "medium", usage_events=self.usage_events)
        assert b"Synthetic evidence" in request and b"schema_version" in schema
        assert str(self.task).encode() not in request
        if b"MAP SUMMARIES JSONL" in request:
            package, stage, segment = self.task / "reduce", "reduce", "segment-1"
        elif b"not an intermediate map" in request:
            package, stage, segment = self.task / "direct", "direct", "segment-1"
        else:
            chunk = "c001" if not self.calls else "c002"
            package, stage = self.task / "maps" / chunk, f"map:{chunk}"
            segment = "segment-1" if chunk == "c001" else "segment-2"
        self.calls.append(stage)
        manifest = json.loads((package / "manifest.json").read_bytes())
        reply = json.dumps(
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
                        {"text": "Validated synthetic note.", "segment_ids": [segment]},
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
                "coverage": {"status": "complete", "chunk_ids": manifest["chunk_ids"]},
            }
        ).encode()
        if not self.usage_events:
            return reply
        return Execution(
            reply, TokenCounts(input_tokens=500, cached_input_tokens=25, output_tokens=80)
        )


@contextmanager
def _server(
    root: Path,
    runner: Runner | None,
    *,
    usage_events: bool = False,
    gateway: PreviewGateway | None = None,
) -> Iterator[PreviewServer]:
    with PreviewServer(
        [],
        0,
        import_dir=root,
        summary_runner=runner,
        summary_usage_events=usage_events,
        gateway=gateway,
    ) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()


def _request(
    server: PreviewServer,
    path: str,
    body: dict[str, object] | bytes | None = None,
    *,
    origin: str | None = None,
    range_header: str | None = None,
    declared_length: int | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
    try:
        conn.request(
            "GET" if body is None else "POST",
            server.prefix + path,
            body=json.dumps(body) if isinstance(body, dict) else body,
            headers={
                "Origin": origin or f"http://{server.authority}",
                "X-AutoPodcast-Import": "1",
                "Content-Type": "application/json",
                **({"Range": range_header} if range_header else {}),
                **({"Content-Length": str(declared_length)} if declared_length is not None else {}),
            },
        )
        res = conn.getresponse()
        return res.status, dict(res.getheaders()), res.read()
    finally:
        conn.close()


def _wait(server: PreviewServer, route: str, expected: str) -> dict[str, Any]:
    deadline = monotonic() + 5
    while monotonic() < deadline:
        code, _, payload = _request(server, route + "summary")
        if code == 200:
            result: dict[str, Any] = json.loads(payload)
            if result["next"] == expected:
                return result
        sleep(0.03)
    pytest.fail("Browser summary did not reach expected state")


_OPTIONS: dict[str, object] = {"model": "gpt-6-luna", "effort": "medium"}


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("usage_events", [False, True])
def test_summary_flow_requires_fresh_scope_and_exports(
    tmp_path: Path, multi: bool, usage_events: bool
) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root, multi=multi)
    fake = Fake(workspace, usage_events=usage_events)
    route = f"imports/{workspace.name}/"
    stages = ["map:c001", "map:c002", "reduce"] if multi else ["direct"]
    speed = "standard" if usage_events else "default"
    with _server(root, fake, usage_events=usage_events) as server:
        for index, stage in enumerate(stages):
            _wait(server, route, stage.split(":")[0])
            assert (
                _request(server, route + "prepare-summary", _OPTIONS, origin="http://else.test")[0]
                == 403
            )
            code, _, body = _request(server, route + "prepare-summary", _OPTIONS)
            assert code == 200 and len(fake.calls) == index
            assert b"Synthetic evidence" not in body and str(workspace).encode() not in body
            receipt = json.loads(body)
            assert receipt["stage"] == stage.split(":")[0] and receipt["model"] == "gpt-6-luna"
            assert receipt["speed"] == speed
            assert len(list((fake.task / "codex-usage").glob("*.json"))) == index
            consent: dict[str, object] = {"approval": receipt["approval"], "included_only": True}
            assert (
                _request(server, route + "send-summary", consent | {"included_only": False})[0]
                == 409
            )
            assert (
                _request(server, route + "send-summary", consent | {"included_only": 1})[0] == 400
            )
            assert len(fake.calls) == index
            assert _request(server, route + "send-summary", consent)[0] == 202
            # Replay is rejected even if the first send has already completed.
            assert _request(server, route + "send-summary", consent)[0] == 409
        exported = _wait(server, route, "export")
        usage = exported["usage"]
        assert usage["stage"] == ("reduce" if multi else "direct")
        assert usage["requested_speed"] == speed
        assert usage["tokens"] == (
            {"input": "500", "cached_input": "25", "output": "80", "total": "580"}
            if usage_events
            else None
        )
        assert not {"reference_price", "request_id", "billing_mode"} & usage.keys()
        assert fake.calls == stages
        attempts = list((fake.task / "codex-usage").glob("*.json"))
        assert len(attempts) == len(stages)
        for attempt in attempts:
            saved = json.loads(attempt.read_bytes())
            assert saved["requested_speed"] == speed and saved["state"] == "response_received"
            if usage_events:
                assert saved["tokens"]["total_tokens"] == 580
                assert saved["tokens"]["cached_input_tokens"] == 25
            else:
                assert saved["tokens"] is None
        code, _, data = _request(server, route + "data")
        assert code == 200 and json.loads(data)["sections"][0]["entries"][0]["segment_ids"]
        code, headers, note = _request(server, route + "note")
        assert code == 200 and headers["Content-Disposition"] == 'attachment; filename="Podcast.md"'
        assert b"[[#^seg-1|" in note and b"Synthetic preview" in note
    with _server(root, None) as server:
        report = _wait(server, route, "export")
        assert report["enabled"] is False
        assert _request(server, route + "data")[0] == 200
        code, headers, audio = _request(server, route + "audio", range_header="bytes=0-11")
        assert code == 206 and audio.startswith(b"RIFF") and "Content-Range" in headers
        assert _request(server, route + "note")[2] == note
        newest = max(attempts, key=lambda path: path.stat().st_mtime_ns)
        newest.write_text("invalid private receipt")
        assert _wait(server, route, "export")["usage"] == {"state": "unavailable"}
        assert _request(server, route + "note")[2] == note
        identity = workspace / "episode.json"
        identity.write_text(json.dumps(json.loads(identity.read_bytes()) | {"language": "fr"}))
        assert _request(server, route + "data")[0] == _request(server, route + "note")[0] == 409
    assert all(p.name == "prompt.md" for p in root.rglob("*.md"))


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("filename", ["prompt.md", "summary.schema.json"])
def test_changed_request_bytes_cannot_use_prior_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str
) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root, multi=True)
    fake = Fake(workspace)
    route = f"imports/{workspace.name}/"
    with _server(root, fake) as server:
        code, _, body = _request(server, route + "prepare-summary", _OPTIONS)
        assert code == 200
        token = json.loads(body)["approval"]
        original = provider._read

        def changed(path: Path, limit: int) -> bytes:
            data = original(path, limit)
            return b"!" + data[1:] if path.name == filename else data

        monkeypatch.setattr(provider, "_read", changed)
        assert (
            _request(server, route + "send-summary", {"approval": token, "included_only": True})[0]
            == 202
        )
        deadline = monotonic() + 5
        while monotonic() < deadline and _wait(server, route, "map")["attempt"] != "stopped":
            sleep(0.03)
        assert _wait(server, route, "map")["attempt"] == "stopped"
        assert fake.calls == [] and not (fake.task / "codex-usage").exists()


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_expired_approval_cannot_send(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root)
    fake = Fake(workspace)
    route = f"imports/{workspace.name}/"
    monkeypatch.setattr(browser_summary, "_CONSENT_SECONDS", 0)
    with _server(root, fake) as server:
        code, _, body = _request(server, route + "prepare-summary", _OPTIONS)
        assert code == 200
        consent = {"approval": json.loads(body)["approval"], "included_only": True}
        assert _request(server, route + "send-summary", consent)[0] == 409
        assert not fake.calls and not (fake.task / "codex-usage").exists()


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_ambiguous_provider_failure_stops_new_browser_requests(tmp_path: Path) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root)
    route = f"imports/{workspace.name}/"

    class Failed:
        calls = 0

        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            self.calls += 1
            raise CodexError("Synthetic failure; delivery unknown")

    fake = Failed()
    with _server(root, fake) as server:
        code, _, body = _request(server, route + "prepare-summary", _OPTIONS)
        assert code == 200
        consent = {"approval": json.loads(body)["approval"], "included_only": True}
        assert _request(server, route + "send-summary", consent)[0] == 202
        _wait(server, route, "review_attempt")
        assert _request(server, route + "prepare-summary", _OPTIONS)[0] == 409
        assert _request(server, route + "send-summary", consent)[0] == 409
        assert fake.calls == 1


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("stage", ["direct", "map", "reduce"])
def test_recover_retained_reply_with_provider_disabled(tmp_path: Path, stage: str) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root, multi=stage != "direct")
    route = f"imports/{workspace.name}/"

    class Rejected(Fake):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            raw = super().execute(request, schema, settings)
            assert isinstance(raw, bytes)
            if self.calls[-1].split(":")[0] != stage:
                return raw
            reply = json.loads(raw)
            reply["quotes"] = [{"quote": "fabricated <script>", "segment_ids": ["segment-1"]}]
            return json.dumps(reply).encode()

    fake = Rejected(workspace)
    with _server(root, fake) as server:
        for step in ["map", "map", "reduce"] if stage == "reduce" else [stage]:
            _wait(server, route, step)
            code, _, payload = _request(server, route + "prepare-summary", _OPTIONS)
            assert code == 200
            consent = {"included_only": True, "approval": json.loads(payload)["approval"]}
            assert _request(server, route + "send-summary", consent)[0] == 202
        _wait(server, route, f"review_{stage}")
    calls = fake.calls.copy()
    with _server(root, None) as server:
        code, _, diagnostic = _request(server, route + "recovery")
        assert (
            code == 200
            and b"fabricated" not in diagnostic
            and str(workspace).encode() not in diagnostic
        )
        info = json.loads(diagnostic)
        assert info["issue"] == "quote_mismatch" and info["quote_index"] == 0
        resource = route + "recovery/" + info["version"]
        code, headers, original = _request(server, resource)
        assert (
            code == 200
            and headers["Content-Disposition"] == 'attachment; filename="Codex-response.json"'
        )
        retained = next(path for path in fake.task.glob("*.json") if path.read_bytes() == original)
        fixed = json.loads(original)
        fixed["quotes"][0]["quote"] = "Synthetic evidence"
        assert _request(server, resource, fixed, origin="http://else.test")[0] == 403
        # Oversize is refused on the header; sending the payload can race the close.
        assert _request(server, resource, b"", declared_length=512 * 1024 + 1)[0] == 413
        assert _request(server, resource, original)[0] == 422
        assert _request(server, resource, b'{"quotes":[],"quotes":[]}')[0] == 422
        assert _request(server, resource, fixed | {"task_id": "task_" + "b" * 32})[0] == 422
        with _workspace_lock(workspace):
            assert _request(server, resource, fixed)[0] == 409
        package = fake.task / ("maps/c001" if stage == "map" else stage)
        prompt = package / "prompt.md"
        issued = prompt.read_bytes()
        prompt.write_bytes(issued + b"changed")
        assert _request(server, resource, fixed)[0] == 422
        prompt.write_bytes(issued)
        if stage == "map":
            duplicate = retained.with_name("unvalidated-c001-" + "f" * 32 + ".json")
            duplicate.write_bytes(original)
            assert _request(server, route + "recovery")[0] == 409
            assert _request(server, resource, fixed)[0] == 409
            duplicate.unlink()
        retained.write_bytes(original + b"\n")
        assert _request(server, resource)[0] == 409
        assert _request(server, resource, fixed)[0] == 409
        retained.write_bytes(original)
        assert _request(server, resource, fixed)[0] == 200
        _wait(server, route, "map" if stage == "map" else "export")
        assert _request(server, resource, fixed)[0] == 409
        assert retained.read_bytes() == original and fake.calls == calls
        if stage != "map":
            code, _, note = _request(server, route + "note")
            assert code == 200 and b"[[#^seg-1|" in note


def test_real_browser_provider_requires_explicit_inbox_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runners: list[Runner | None] = []
    events: list[bool] = []

    def start(*args: Any, **kwargs: Any) -> None:
        runners.append(kwargs["summary_runner"])
        events.append(kwargs["summary_usage_events"])

    monkeypatch.setattr(cli, "serve_preview", start)
    prefix = ["episode", "preview"]
    result = CliRunner().invoke(app, [*prefix, "--codex"])
    assert result.exit_code == 1 and "requires --import-dir" in result.stderr and not runners
    inbox = [*prefix, "--import-dir", str(tmp_path)]
    assert CliRunner().invoke(app, inbox).exit_code == 0
    assert CliRunner().invoke(app, [*inbox, "--codex"]).exit_code == 0
    assert len(runners) == 2 and runners[0] is None and isinstance(runners[1], provider.LocalCodex)
    assert events == [False, True]


class CloudLabels(PreviewGateway):
    """Exercise the cloud consent UI while retaining only an in-memory mock."""

    @property
    def live(self) -> bool:
        return True


def simulated_gateway(
    direct: Fake, mapped: Fake, *, reject_direct: bool = False, cloud_labels: bool = False
) -> PreviewGateway:
    settings = GatewaySettings(
        URL if cloud_labels else "https://gateway.example/v1",
        "private-fixture-credential",
        "fixture-cloud-only" if cloud_labels else "podcast-summary",
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST" and request.url == settings.endpoint()
        payload = json.loads(request.content)
        prompt = payload["messages"][1]["content"].encode()
        single = b"not an intermediate map" in prompt
        runner = direct if single else mapped
        raw = runner.execute(
            prompt,
            json.dumps(payload["response_format"]).encode(),
            Settings("gpt-6-luna", "medium"),
        )
        assert isinstance(raw, bytes)
        reply = json.loads(raw)
        if reject_direct and single:
            reply["quotes"] = [{"quote": "fabricated", "segment_ids": ["segment-1"]}]
        elif b"MAP SUMMARIES JSONL" in prompt:
            reply["quotes"] = [{"translation": "合成證據", "segment_ids": ["segment-1"]}]
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": json.dumps(reply)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 9007199254740993, "completion_tokens": 0},
            },
        )

    route = CloudLabels if cloud_labels else PreviewGateway
    return route(settings, httpx2.MockTransport(handler))


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("live", [False, True])
def test_gateway_browser_scope(tmp_path: Path, multi: bool, live: bool) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root, multi=multi)
    fake = Fake(workspace)
    gateway = simulated_gateway(fake, fake, cloud_labels=live)
    route = f"imports/{workspace.name}/"
    options: dict[str, object] = {"provider": "gateway", "model": gateway.settings.model}
    with _server(root, Fake(workspace), gateway=gateway) as server:
        prepare, send = route + "prepare-summary", route + "send-summary"
        if live:
            assert _request(server, prepare, options)[0] == 409
        options["gateway_live"] = live
        assert _request(server, prepare, options | {"endpoint": "https://other.example"})[0] == 400
        assert _request(server, prepare, options | {"model": "other"})[0] == 409
        for index, stage in enumerate(["map", "map", "reduce"] if multi else ["direct"]):
            status = _wait(server, route, stage)
            assert status["gateway_model"] == gateway.settings.model
            assert gateway.settings.api_key not in json.dumps(status)
            stale = json.loads(_request(server, prepare, options)[2])["approval"]
            code, _, body = _request(server, prepare, options)
            assert code == 200 and gateway.settings.api_key.encode() not in body
            scope = json.loads(body)
            assert scope["gateway_live"] is status["gateway_live"] is live
            assert scope["endpoint"] == str(gateway.settings.endpoint())
            assert scope["stage"] == stage and len(scope["body_sha256"]) == 64
            consent: dict[str, object] = {"approval": scope["approval"], "gateway_no_paid": True}
            if live:
                assert _request(server, send, consent)[0] == 409
            assert _request(server, send, consent | {"gateway_live": not live})[0] == 409
            consent["gateway_live"] = live
            assert _request(server, send, consent | {"approval": stale})[0] == 409
            assert _request(server, send, consent | {"gateway_no_paid": False})[0] == 409
            assert (
                _request(server, send, {"approval": scope["approval"], "included_only": True})[0]
                == 409
            )
            assert len(fake.calls) == index
            assert _request(server, send, consent)[0] == 202
            assert _request(server, send, consent)[0] == 409
            if stage == "map":
                deadline = monotonic() + 5
                while len(fake.calls) == index and monotonic() < deadline:
                    sleep(0.03)
        assert _wait(server, route, "export")["attempt"] == "validated"
    with _server(root, None) as server:
        saved = _wait(server, route, "export")
        count = 3 if multi else 1
        assert saved["gateway_estimate"] is None
        assert saved["gateway_totals"].pop("duration_ms").isdigit()
        assert saved["gateway_totals"] == {
            "receipts": str(count),
            "prompt_tokens": str(9007199254740993 * count),
            "completion_tokens": "0",
        }
        assert saved["gateway_model"] is None and saved["gateway_usage"]["tokens"] == {
            "prompt_tokens": "9007199254740993",
            "completion_tokens": "0",
        }
        assert _request(server, route + "note")[0] == 200
        for receipt in (fake.task / "gateway-usage").glob("*.json"):
            receipt.write_bytes(b"invalid")
        damaged = _wait(server, route, "export")
        assert damaged["gateway_usage"] == damaged["gateway_totals"] == {"state": "unavailable"}


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(
    "content", ["error: private-fixture-credential", r'{"text":"\u0070rivate-fixture-credential"}']
)
def test_gateway_credential_echo_never_reaches_recovery(tmp_path: Path, content: str) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root)
    route = f"imports/{workspace.name}/"
    settings = GatewaySettings(
        "https://gateway.example/v1", "private-fixture-credential", "podcast-summary"
    )

    def echo(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ]
            },
        )

    gateway = PreviewGateway(settings, httpx2.MockTransport(echo))
    with _server(root, None, gateway=gateway) as server:
        options: dict[str, object] = {"provider": "gateway", "model": settings.model}
        scope = json.loads(_request(server, route + "prepare-summary", options)[2])
        assert (
            _request(
                server,
                route + "send-summary",
                {"approval": scope["approval"], "gateway_no_paid": True},
            )[0]
            == 202
        )
        report = _wait(server, route, "review_attempt")
        assert report["gateway_usage"]["state"] == "delivery_unknown"
        assert _request(server, route + "recovery")[0] == 409
        assert _request(server, route + "prepare-summary", options)[0] == 409
        assert not list(workspace.rglob("gateway-direct-response.json"))


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("pause", [False, True])
def test_episode_run_preview(tmp_path: Path, pause: bool) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root, multi=True)
    entered = threading.Event()
    release = threading.Event()

    class Delayed(Fake):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes | Execution:
            if not self.calls:
                entered.set()
                assert release.wait(8)
            return super().execute(request, schema, settings)

    fake = Delayed(workspace)
    gateway = simulated_gateway(fake, fake)
    route = f"imports/{workspace.name}/"
    options: dict[str, object] = {
        "provider": "gateway",
        "model": gateway.settings.model,
        "whole_episode": True,
    }
    with _server(root, None, gateway=gateway) as server:

        def prepare() -> dict[str, object]:
            response = _request(server, route + "prepare-summary", options)
            assert response[0] == 200
            scope = json.loads(response[2])
            assert scope["episode"]["chunks"] == (["c002"] if fake.calls else ["c001", "c002"])
            return {"approval": scope["approval"], "gateway_no_paid": True, "whole_episode": True}

        consent = prepare()
        send, stop = route + "send-summary", route + "stop-summary"
        assert _request(server, send, consent | {"whole_episode": False})[0] == 409
        assert _request(server, send, consent | {"gateway_live": True})[0] == 409
        assert _request(server, send, consent)[0] == 202
        try:
            assert entered.wait(5)
            running = _wait(server, route, "running")["episode_run"]
            assert running["total"] == 3 and running["completed"] == 0
            body = {"run_id": running["run_id"]}
            assert _request(server, stop, body, origin="https://example.org")[0] == 403
            assert _request(server, stop, {"run_id": "x" * 32})[0] == 409
            if pause:
                assert _request(server, stop, body)[0] == 202
                assert _wait(server, route, "running")["episode_run"]["stopping"]
        finally:
            release.set()
        if pause:
            assert _wait(server, route, "map")["chunk"] == "c002"
            assert fake.calls == ["map:c001"]
            assert _request(server, send, consent)[0] == 409
            assert _request(server, send, prepare())[0] == 202
        assert _wait(server, route, "export")["gateway_totals"]["receipts"] == "3"
        assert _request(server, stop, body)[0] == 409
        assert fake.calls == ["map:c001", "map:c002", "reduce"]


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_episode_run_close_stops_before_job_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    workspace = synthetic(root, multi=True)
    entered = threading.Event()
    release = threading.Event()

    class Held(Fake):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes | Execution:
            entered.set()
            assert release.wait(5)
            return super().execute(request, schema, settings)

    fake = Held(workspace)
    gateway = simulated_gateway(fake, fake)
    with PreviewServer([], 0, import_dir=root, gateway=gateway) as server:
        service = server.summaries
        assert service is not None and server.jobs is not None
        cleanup = server.jobs.close

        def delayed_cleanup() -> None:
            try:
                assert service is not None
                assert service.status(workspace.name)["episode_run"] == expected
            finally:
                release.set()
                cleanup()

        scope = service.prepare_gateway(
            workspace.name, gateway.settings.model, live=False, whole_episode=True
        )
        service.send(
            workspace.name,
            str(scope["approval"]),
            included_only=True,
            gateway_live=False,
            whole_episode=True,
        )
        assert entered.wait(4)
        run = service.status(workspace.name)["episode_run"]
        assert isinstance(run, dict)
        expected = run | {"stopping": True}
        monkeypatch.setattr(server.jobs, "close", delayed_cleanup)
    assert fake.calls == ["map:c001"]
    assert (fake.task / "map-results/c001.json").is_file()
