"""Privacy-preserving local receipts; credits are reference estimates, not billing."""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic_ns
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from autopodcast.artifacts import publish_new_file
from autopodcast.json_input import JSONInputError, parse_json

PRICE_SOURCE = "https://developers.openai.com/codex/pricing#token-rates"
# Published standard-speed Codex credits per million tokens, snapshot 2026-12-03.
RATES = {
    "gpt-6-luna": ("2.5", "0.25", "12.5"),
    "gpt-6-sol": ("50", "5", "250"),
    "gpt-6.1-sol": ("50", "2.5", "250"),
    "gpt-6.1-terra": ("25", "1.25", "125"),
}
Speed = Literal["default", "standard"]
Stage = Literal["map", "reduce"]


class TokenCounts(BaseModel, strict=True, frozen=True):
    input_tokens: int = Field(ge=0, le=2**63 - 1)
    cached_input_tokens: int = Field(ge=0, le=2**63 - 1)
    output_tokens: int = Field(ge=0, le=2**63 - 1)
    cache_write_input_tokens: int | None = Field(default=None, ge=0, le=2**63 - 1)
    reasoning_output_tokens: int | None = Field(default=None, ge=0, le=2**63 - 1)


class _Event(BaseModel, strict=True):
    type: str
    usage: TokenCounts | None = None


def completed_usage(stdout: bytes) -> TokenCounts | None:
    """Extract only a single successful turn total from already bounded stdout."""
    usage = None
    for line in stdout.split(b"\n"):
        if not line.strip():
            continue
        try:
            event = parse_json(_Event, line)
        except JSONInputError:
            return None
        if event.type == "turn.completed":
            if usage is not None or event.usage is None:
                return None
            usage = event.usage
    if (
        usage is None
        or usage.cached_input_tokens > usage.input_tokens
        or (usage.reasoning_output_tokens or 0) > usage.output_tokens
        # Pinned CLI emits default zeros when it received no token totals.
        or usage.input_tokens + usage.output_tokens == 0
    ):
        return None
    return usage


@dataclass(frozen=True)
class Execution:
    response: bytes
    tokens: TokenCounts | None


@dataclass(frozen=True)
class Estimate:
    credits: str
    rate_source: str
    rate_snapshot: str
    per_million_input: str
    per_million_cached_input: str
    per_million_output: str


def estimate(model: str, speed: Speed, counts: TokenCounts | None) -> Estimate | None:
    rates = RATES.get(model)
    if speed != "standard" or rates is None or counts is None:
        return None
    ordinary, cached, output = map(Decimal, rates)
    cost = (
        ordinary * (counts.input_tokens - counts.cached_input_tokens)
        + cached * counts.cached_input_tokens
        + output * counts.output_tokens
    ) / 1_000_000
    return Estimate(format(cost, "f"), PRICE_SOURCE, "2026-12-03", *rates)


@dataclass
class Receipt:
    request_id: str
    stage: Stage
    chunk: str | None
    requested_model: str
    effort: str
    requested_speed: Speed
    started_at: str
    state: Literal["started", "response_received", "failed"] = "started"
    elapsed_ms: int | None = None
    tokens: TokenCounts | None = None

    def contents(self) -> dict[str, object]:
        tokens = self.tokens
        price = estimate(self.requested_model, self.requested_speed, tokens)
        return {
            "receipt_version": "1.0",
            "request_id": self.request_id,
            "stage": self.stage,
            "chunk": self.chunk,
            "requested_model": self.requested_model,
            "provider_model": None,
            "effort": self.effort,
            "requested_speed": self.requested_speed,
            "provider_speed": None,
            "started_at": self.started_at,
            "state": self.state,
            "elapsed_ms": self.elapsed_ms,
            "tokens": None
            if tokens is None
            else {
                **tokens.model_dump(),
                "uncached_input_tokens": tokens.input_tokens - tokens.cached_input_tokens,
                "total_tokens": tokens.input_tokens + tokens.output_tokens,
            },
            "reference_price": None if price is None else asdict(price),
            "billing_mode": "included_only_operator_asserted",
        }


class UsageAttempt:
    """Publish a private start record before execution; replace only that record on finish."""

    def __init__(
        self, task: Path, stage: Stage, chunk: str | None, model: str, effort: str, speed: Speed
    ) -> None:
        directory = task / "codex-usage"
        directory.mkdir(mode=0o700, exist_ok=True)
        request_id = uuid4().hex
        self.path = directory / f"{request_id}.json"
        self.receipt = Receipt(
            request_id,
            stage,
            chunk,
            model,
            effort,
            speed,
            datetime.now(UTC).isoformat(timespec="milliseconds"),
        )
        self.started_ns = monotonic_ns()
        publish_new_file(self.path, self._encoded())

    def _encoded(self) -> bytes:
        return (json.dumps(self.receipt.contents(), ensure_ascii=True, indent=2) + "\n").encode()

    def finish(self, *, succeeded: bool, tokens: TokenCounts | None) -> None:
        self.receipt.state = "response_received" if succeeded else "failed"
        self.receipt.tokens = tokens
        self.receipt.elapsed_ms = (monotonic_ns() - self.started_ns) // 1_000_000
        temp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
                stream.write(self._encoded())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
