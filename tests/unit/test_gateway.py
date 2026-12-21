"""Offline Gateway contract. No client, server, account or socket is needed."""

import json
from collections.abc import Iterator
from dataclasses import replace
from hashlib import sha256

import httpx2
import pytest

from autopodcast.providers import gateway
from autopodcast.providers.base import SummaryRequest, execute_once
from autopodcast.providers.gateway import (
    Format,
    GatewayError,
    GatewayProvider,
    GatewayScope,
    GatewaySettings,
)

SETTINGS = GatewaySettings("http://127.0.0.1:8317/v1/", "secret-sentinel", "local/summary")
ENDPOINT = "http://127.0.0.1:8317/v1/chat/completions"
REQUEST = SummaryRequest("逐字稿".encode(), b'{"type":"object"}')
MESSAGE = {"role": "assistant", "content": '{"answer":1}'}
CHOICE = {"finish_reason": "stop", "message": MESSAGE}


def forbidden(request: httpx2.Request) -> httpx2.Response:
    pytest.fail("unexpected request")


@pytest.mark.parametrize("mode", ["json_schema", "json_object", "text"])
def test_one_approved_request(mode: Format) -> None:
    events: list[str] = []
    scopes: list[GatewayScope] = []

    def confirm(scope: GatewayScope) -> bool:
        events.append("confirm")
        scopes.append(scope)
        return True

    def send(post: httpx2.Request) -> httpx2.Response:
        events.append("POST")
        assert post.method == "POST" and str(post.url) == ENDPOINT
        assert post.headers["authorization"] == "Bearer secret-sentinel"
        assert post.headers["accept-encoding"] == "identity"
        assert post.extensions["timeout"]["read"] == 300
        assert scopes == [
            GatewayScope(
                ENDPOINT, SETTINGS.model, mode, sha256(post.content).hexdigest(), len(post.content)
            )
        ]
        assert SETTINGS.api_key not in repr(scopes) + repr(SETTINGS) + post.content.decode()
        body = json.loads(post.content)
        assert body["model"] == SETTINGS.model and body["stream"] is False
        assert body["messages"][1] == {"role": "user", "content": "逐字稿"}
        if mode == "json_schema":
            assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}
        else:
            assert REQUEST.schema.decode() in body["messages"][0]["content"]
            if mode == "text":
                assert "response_format" not in body
            else:
                assert body["response_format"] == {"type": mode}
        return httpx2.Response(
            200,
            json={
                "model": "upstream",
                "choices": [CHOICE],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            },
        )

    provider = GatewayProvider(httpx2.MockTransport(send), confirm=confirm)
    result = provider.execute(
        REQUEST.prompt, REQUEST.schema, replace(SETTINGS, response_format=mode)
    )
    assert events == ["confirm", "POST"]
    assert result.response == b'{"answer":1}'
    assert result.tokens and result.tokens.total_tokens == 17
    assert result.reported_model == "upstream"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/v1",
        "http://127.0.0.1.example.org/v1",
        "https://example.org/v1?key=x",
        "https://example.org/v1#test",
        "https://user:pass@example.org/v1",
        "https://host:65536/v1",
        "https://host/chat/completions",
        "file:///v1",
        "https://:443/v1",
        "https://host:bad/v1",
        "https://host:/v1",
        "https://]/v1",
        "https://.../v1",
        "https://foo..bar/v1",
        "https://-foo.example/v1",
        "https://999.1.2.3/v1",
        "https://[127.0.0.1]/v1",
        "https://[::zz]/v1",
    ],
)
def test_invalid_destination_never_prompts_or_sends(url: str) -> None:
    provider = GatewayProvider(httpx2.MockTransport(forbidden), confirm=lambda _: pytest.fail())
    with pytest.raises(GatewayError):
        execute_once(provider, REQUEST, replace(SETTINGS, base_url=url))


def test_no_dispatch_without_valid_input_and_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    scopes: list[GatewayScope] = []

    def cancel(scope: GatewayScope) -> bool:
        scopes.append(scope)
        return False

    provider = GatewayProvider(httpx2.MockTransport(forbidden), confirm=cancel)
    for settings in (
        replace(SETTINGS, api_key=""),
        replace(SETTINGS, model=""),
        replace(SETTINGS, timeout_seconds=0),
        replace(SETTINGS, api_key="invalid\r\nkey"),
    ):
        with pytest.raises(GatewayError):
            execute_once(provider, REQUEST, settings)
    for schema in (b"{}", b"bad", b'{"type":"object","type":"object"}'):
        with pytest.raises(GatewayError):
            provider.execute(b"prompt", schema, SETTINGS)
    with monkeypatch.context() as patch:
        patch.setattr(gateway, "_REQUEST_LIMIT", REQUEST.size_bytes)
        with pytest.raises(GatewayError, match="Oversized"):
            execute_once(provider, REQUEST, SETTINGS)
    assert scopes == []
    with pytest.raises(GatewayError, match="cancelled"):
        execute_once(provider, REQUEST, replace(SETTINGS, base_url="https://example.org/v1"))
    assert len(scopes) == 1


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (307, "307"),
        (401, "authentication"),
        (403, "denied"),
        (404, "endpoint"),
        (429, "quota"),
        (503, "503"),
        (0, "timeout"),
        (-1, "transport"),
    ],
)
def test_no_retry_redirect_or_leak(
    status: int, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    calls = []

    def send(post: httpx2.Request) -> httpx2.Response:
        calls.append(str(post.url))
        if status == 0:
            raise httpx2.ReadTimeout(SETTINGS.api_key)
        if status == -1:
            raise httpx2.ConnectError(SETTINGS.api_key)
        return httpx2.Response(
            status, headers={"location": "https://other.example/"}, text=SETTINGS.api_key
        )

    provider = GatewayProvider(httpx2.MockTransport(send), confirm=lambda _: True)
    with pytest.raises(GatewayError, match=reason) as error:
        execute_once(provider, REQUEST, SETTINGS)
    assert calls == [ENDPOINT]
    assert SETTINGS.api_key not in str(error.value) + caplog.text


@pytest.mark.parametrize(
    "raw",
    [
        b"bad",
        b'{"choices":[]}',
        b'{"choices":[],"choices":[]}',
        *[
            json.dumps({"choices": [choice]}).encode()
            for choice in (
                CHOICE | {"finish_reason": "length"},
                CHOICE | {"message": MESSAGE | {"refusal": "blocked"}},
                CHOICE | {"message": MESSAGE | {"tool_calls": [{}]}},
                CHOICE | {"message": MESSAGE | {"function_call": {}}},
                CHOICE | {"message": MESSAGE | {"content": "   "}},
            )
        ],
    ],
)
def test_reject_bad_envelope(raw: bytes) -> None:
    provider = GatewayProvider(
        httpx2.MockTransport(lambda _: httpx2.Response(200, content=raw)), confirm=lambda _: True
    )
    with pytest.raises(GatewayError):
        execute_once(provider, REQUEST, SETTINGS)


def test_unknown_usage_and_bounded_content(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = GatewayProvider(
        httpx2.MockTransport(lambda _: httpx2.Response(200, json={"choices": [CHOICE]})),
        confirm=lambda _: True,
    )
    assert execute_once(provider, REQUEST, SETTINGS).tokens is None
    monkeypatch.setattr(gateway, "_CONTENT_LIMIT", 1)
    with pytest.raises(GatewayError, match="content"):
        execute_once(provider, REQUEST, SETTINGS)


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
def test_stream_stops_at_limit_and_closes(encoding: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "_ENVELOPE_LIMIT", 5)

    def stream() -> Iterator[bytes]:
        if encoding == "gzip":
            pytest.fail("compressed data read")
        yield b"123"
        yield b"456"
        pytest.fail("read beyond limit")

    response = httpx2.Response(200, content=stream(), headers={"content-encoding": encoding})
    provider = GatewayProvider(httpx2.MockTransport(lambda _: response), confirm=lambda _: True)
    with pytest.raises(GatewayError, match="Compressed|Oversized"):
        execute_once(provider, REQUEST, SETTINGS)
    assert response.is_closed


def test_ipv6_loopback_is_an_allowed_local_endpoint() -> None:
    settings = replace(SETTINGS, base_url="http://[::1]:8317/v1")
    assert str(settings.endpoint()) == "http://[::1]:8317/v1/chat/completions"


def test_g8_full_episode_reference_price() -> None:
    from autopodcast.providers.gateway_usage import episode_estimate

    assert episode_estimate(10800000, 26) == {
        "duration": "3:00:00",
        "requests": 26,
        "tokens": 346404,
        "luna_reference_usd": "0.0870708",
    }


def test_estimate_uses_full_span_of_overlapping_segments() -> None:
    from autopodcast.episodes.summary_plan import estimate_plan
    from autopodcast.speech.transcript import Transcript, TranscriptSegment

    transcript = Transcript(
        schema_version="1.0",
        episode_id="e",
        transcript_id="t",
        asr_model="test",
        segments=[
            TranscriptSegment(id="a", start_ms=5000, end_ms=25000, raw_text="a"),
            TranscriptSegment(id="b", start_ms=6000, end_ms=7000, raw_text="b"),
        ],
    )
    estimate = estimate_plan({"task_id": "t", "next": "direct", "total_chunks": 1}, transcript)
    assert estimate and estimate["duration"] == "0:00:20" and estimate["requests"] == 1
    assert (
        estimate_plan({"task_id": "t", "next": "review_map", "total_chunks": 1}, transcript) is None
    )


def test_direct_openai_is_pinned_and_requires_reported_model() -> None:
    from autopodcast.providers.gateway import OPENAI_URL

    config = GatewaySettings(OPENAI_URL, "sk-" + "z" * 32, "gpt-6-luna", openai=True)
    for invalid in (
        replace(config, base_url="https://other.invalid/v1"),
        replace(config, model="other"),
        replace(config, response_format="text"),
    ):
        with pytest.raises(GatewayError):
            invalid.endpoint()
    with pytest.raises(GatewayError):
        config.live_transport()
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json={"choices": [CHOICE]}))
    with pytest.raises(GatewayError, match="OpenAI model"):
        execute_once(GatewayProvider(transport, confirm=lambda _: True), REQUEST, config)
