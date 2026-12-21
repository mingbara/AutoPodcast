"""Single supervised Chat Completions request through an injected transport."""

import json
import os
import re
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256
from io import StringIO
from ipaddress import ip_address
from pathlib import Path
from typing import Literal

import httpx2
from dotenv import dotenv_values
from pydantic import BaseModel, Field, RootModel

from autopodcast.providers.base import ProviderError, SummaryResponse
from autopodcast.providers.gateway_usage import MODEL_PATTERN
from autopodcast.providers.gateway_usage import Format as Format
from autopodcast.providers.gateway_usage import GatewayUsage as GatewayUsage
from autopodcast.storage.json_input import JSONInputError, parse_json, read_bounded

URL = "http://127.0.0.1:8317/v1"
MODEL = "gpt-6-luna"
OPENAI_URL = "https://api.openai.com/v1"
OPENAI_OUTPUT_LIMIT = 16384
_REQUEST_LIMIT = 20 * 1024 * 1024
_ENVELOPE_LIMIT = 4 * 1024 * 1024
_CONTENT_LIMIT = 512 * 1024


class GatewayError(ProviderError):
    """Safe for display. Never include HTTP bodies or exception text."""


def gateway_environment() -> dict[str, str]:
    """Read only the current directory. Never export secrets into the process."""
    names = (
        "AI_BASE_URL",
        "AI_MODEL",
        "AI_API_KEY",
        "AI_RESPONSE_FORMAT",
        "AI_TIMEOUT_SECONDS",
        "AI_MAX_RETRIES",
        "ALLOW_CLOUD_EXPORT",
        "ALLOW_PAID_API",
        "AI_CLIPROXY_DIR",
    )
    try:
        raw = read_bounded(Path(".env"), 64 * 1024)
        values = dotenv_values(stream=StringIO(raw.decode("utf-8-sig")), interpolate=False)
    except FileNotFoundError:
        values = {}
    except (OSError, UnicodeError, JSONInputError):
        raise GatewayError("Cannot read Gateway .env") from None
    return {
        name: os.environ.get(name, values.get(name) or "")
        for name in names
        if name in os.environ or name in values
    }


@dataclass(frozen=True)
class GatewaySettings:
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)
    model: str
    response_format: Format = "json_schema"
    timeout_seconds: int = 300

    supervised: bool = False
    openai: bool = False

    def verify_route(self, *, transfer: bool = False) -> None:
        """Recheck client settings. The external operator controls upstream identity."""
        env = gateway_environment()
        if (
            self.openai
            or not self.supervised
            or self.base_url != URL
            or self.model != MODEL
            or self.response_format != "json_schema"
            or env.get("AI_API_KEY") != self.api_key
            or env.get("AI_BASE_URL") != self.base_url
            or env.get("AI_MODEL") != self.model
            or env.get("AI_RESPONSE_FORMAT", "json_schema") != self.response_format
            or env.get("ALLOW_PAID_API", "false") != "false"
            or env.get("AI_MAX_RETRIES", "0") != "0"
            or env.get("AI_CLIPROXY_DIR")
            or (transfer and env.get("ALLOW_CLOUD_EXPORT") != "true")
        ):
            raise GatewayError("Live requests require the verified Gateway route and AI_API_KEY")

    def live_transport(self) -> httpx2.BaseTransport:
        self.verify_route()
        return httpx2.HTTPTransport(verify=True, trust_env=False, retries=0)

    def endpoint(self) -> httpx2.URL:
        if self.openai and (
            self.supervised
            or self.base_url != OPENAI_URL
            or self.model != MODEL
            or self.response_format != "json_schema"
            or not re.fullmatch(r"sk-[A-Za-z0-9_-]{16,512}", self.api_key)
        ):
            raise GatewayError("Invalid direct OpenAI configuration")
        if (
            not re.fullmatch(r"[!-~]{1,4096}", self.api_key)
            or not re.fullmatch(MODEL_PATTERN, self.model)
            or self.api_key in self.model
            or self.response_format not in ("json_schema", "json_object", "text")
            or type(self.timeout_seconds) is not int
            or not 1 <= self.timeout_seconds <= 3600
        ):
            raise GatewayError("Invalid Gateway settings")
        match = re.fullmatch(
            r"https?://(\[[A-Fa-f0-9:.]+\]|[a-zA-Z0-9.-]{1,253})(?::[0-9]{1,5})?/v1/?",
            self.base_url,
        )
        if not match:
            raise GatewayError("Invalid Gateway base URL")
        host = match[1]
        try:
            if host.startswith("["):
                if ip_address(host[1:-1]).version != 6:
                    raise GatewayError("Invalid Gateway IPv6 address")
            elif re.fullmatch(r"[0-9.]+", host):
                ip_address(host)
            elif any(
                not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in host.split(".")
            ):
                raise GatewayError("Invalid Gateway hostname")
            url = httpx2.URL(self.base_url.rstrip("/") + "/chat/completions")
        except (httpx2.InvalidURL, ValueError):
            raise GatewayError("Invalid Gateway base URL") from None
        if not url.host or (url.port is not None and not 1 <= url.port <= 65535):
            raise GatewayError("Invalid Gateway host or port")
        if url.scheme == "http" and url.host not in ("127.0.0.1", "::1"):
            raise GatewayError("Gateway requires HTTPS outside numeric loopback")
        return url


@dataclass(frozen=True)
class GatewayScope:
    endpoint: str
    model: str
    response_format: Format
    body_sha256: str
    size_bytes: int


@dataclass(frozen=True)
class GatewayResponse(SummaryResponse[GatewayUsage]):
    reported_model: str | None = field(default=None, repr=False)


class _Message(BaseModel):
    role: Literal["assistant"]
    content: str
    refusal: None = None
    tool_calls: None = None
    function_call: None = None


class _Choice(BaseModel):
    finish_reason: Literal["stop"]
    message: _Message


class _Envelope(BaseModel):
    choices: list[_Choice] = Field(min_length=1, max_length=1)
    error: None = None
    usage: GatewayUsage | None = None
    model: str | None = Field(default=None, max_length=200)


def _body(prompt: bytes, schema: bytes, settings: GatewaySettings) -> bytes:
    if not prompt.strip() or len(prompt) + len(schema) > _REQUEST_LIMIT:
        raise GatewayError("Empty or oversized Gateway request")
    try:
        contract = parse_json(RootModel[dict[str, object]], schema).root
        if contract.get("type") != "object":
            raise GatewayError("Expected an object schema")
        instruction = (
            "Return only JSON matching the supplied schema. Do not use tools. "
            "Write summary prose in the manifest language. For quotes, select a single "
            "segment ID per entry from supplied raw evidence. Never return a quote field. "
            "The application copies the entire original segment locally. Provide translation "
            "of that whole segment in the summary language when useful, otherwise null. "
            "Use each selection once. Return an empty quotes array if none are needed."
        )
        payload: dict[str, object] = {"model": settings.model, "stream": False}
        if settings.openai:
            payload.update(max_completion_tokens=OPENAI_OUTPUT_LIMIT, store=False)
        if settings.response_format == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "summary", "schema": contract},
            }
        else:
            instruction += "\nJSON Schema:\n" + schema.decode()
            if settings.response_format == "json_object":
                payload["response_format"] = {"type": "json_object"}
        payload["messages"] = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": prompt.decode()},
        ]
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    except (JSONInputError, UnicodeError, RecursionError, ValueError):
        raise GatewayError("Invalid Gateway prompt or schema") from None
    if len(data) > _REQUEST_LIMIT:
        raise GatewayError("Oversized Gateway request")
    return data


_STATUS_ERRORS = {
    401: "Gateway authentication failed",
    403: "Gateway access denied",
    404: "Check Gateway endpoint and model",
    429: "Gateway quota or rate limit reached",
}


def _bounded_body(response: httpx2.Response) -> bytes:
    status = response.status_code
    if status != 200:
        raise GatewayError(_STATUS_ERRORS.get(status, f"Gateway HTTP {status}"))
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise GatewayError("Compressed Gateway response refused")
    body = bytearray()
    for part in response.iter_bytes():
        if len(body) + len(part) > _ENVELOPE_LIMIT:
            raise GatewayError("Oversized Gateway response")
        body.extend(part)
    return bytes(body)


class _Model(BaseModel):
    id: str


class _Models(BaseModel):
    data: list[_Model]


def configured_model_listed(settings: GatewaySettings, transport: httpx2.BaseTransport) -> bool:
    """Probe the optional model list once without exposing unrelated model IDs."""
    request = httpx2.Request(
        "GET",
        settings.endpoint().copy_with(path="/v1/models"),
        headers={"Authorization": f"Bearer {settings.api_key}", "Accept-Encoding": "identity"},
        extensions={"timeout": httpx2.Timeout(settings.timeout_seconds).as_dict()},
    )
    try:
        with closing(transport.handle_request(request)) as response:
            if response.status_code in (404, 405, 501):
                raise GatewayError(
                    "Optional model listing unavailable. Check the configured route."
                )
            models = parse_json(_Models, _bounded_body(response))
            return any(item.id == settings.model for item in models.data)
    except JSONInputError:
        raise GatewayError("Invalid Gateway model list") from None
    except (httpx2.HTTPError, OSError):
        raise GatewayError("Gateway diagnostic failed") from None


def _decode(response: httpx2.Response) -> GatewayResponse:
    try:
        result = parse_json(_Envelope, _bounded_body(response))
    except JSONInputError:
        raise GatewayError("Incomplete or invalid Gateway response") from None
    content = result.choices[0].message.content.encode()
    if not content.strip() or len(content) > _CONTENT_LIMIT:
        raise GatewayError("Empty or oversized Gateway content")
    return GatewayResponse(content, result.usage, result.model)


class GatewayProvider:
    """The caller owns the transport and checks route and billing eligibility."""

    def __init__(
        self, transport: httpx2.BaseTransport, *, confirm: Callable[[GatewayScope], bool]
    ) -> None:
        self._transport = transport
        self._confirm = confirm

    def execute(self, request: bytes, schema: bytes, settings: GatewaySettings) -> GatewayResponse:
        scope, body = prepare_gateway_request(request, schema, settings)
        if self._confirm(scope) is not True:
            raise GatewayError("Gateway request cancelled before sending")
        # Send the approved bytes directly. No redirect handling, proxies or retries here.
        post = httpx2.Request(
            "POST",
            scope.endpoint,
            content=body,
            headers={
                "Authorization": f"Bearer {settings.api_key}",
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
            },
            extensions={"timeout": httpx2.Timeout(settings.timeout_seconds).as_dict()},
        )
        try:
            with closing(self._transport.handle_request(post)) as response:
                result = _decode(response)
                if _echoes_key(result.response, settings.api_key):
                    raise GatewayError("Unsafe Gateway reply discarded")
                if settings.openai and result.reported_model != settings.model:
                    raise GatewayError(
                        "OpenAI model missing or changed. Check delivery and billing."
                    )
                if settings.supervised and result.reported_model != settings.model:
                    raise GatewayError(
                        "CLIProxyAPI model missing or changed. Check delivery before continuing."
                    )
                return result
        except httpx2.TimeoutException:
            raise GatewayError("Gateway timeout, delivery unknown") from None
        except (httpx2.HTTPError, OSError):
            raise GatewayError("Gateway transport failed, delivery unknown") from None


def prepare_gateway_request(
    request: bytes, schema: bytes, settings: GatewaySettings
) -> tuple[GatewayScope, bytes]:
    endpoint = settings.endpoint()

    body = _body(request, schema, settings)
    scope = GatewayScope(
        str(endpoint),
        settings.model,
        settings.response_format,
        sha256(body).hexdigest(),
        len(body),
    )
    return scope, body


def _echoes_key(content: bytes, key: str) -> bool:
    """Check even malformed candidates before retaining them for browser recovery."""
    raw = content.decode()
    if key in raw:
        return True

    # Keys are printable ASCII. Decode JSON escapes that can represent those characters.
    def unescape(match: re.Match[str]) -> str:
        return chr(int(match[1], 16)) if match[1] else match[2]

    return key in re.sub(r'\\(?:u([0-9a-fA-F]{4})|(["\\/]))', unescape, raw)
