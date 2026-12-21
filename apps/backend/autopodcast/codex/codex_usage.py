"""Privacy-preserving local receipts; credits are reference estimates, not billing."""

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic_ns
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, StringConstraints

from autopodcast.providers.base import SummaryResponse
from autopodcast.storage.artifacts import publish_new_file
from autopodcast.storage.json_input import JSONInputError, parse_json, read_bounded
from autopodcast.summaries.summary import Contract, SummaryError

PRICE_SOURCE = "https://developers.openai.com/codex/pricing#token-rates"
# Published standard-speed Codex credits per million tokens, snapshot 2026-12-03.
RATES = {
    "gpt-6-luna": ("2.5", "0.25", "12.5"),
    "gpt-6-sol": ("50", "5", "250"),
    "gpt-6.1-sol": ("50", "2.5", "250"),
    "gpt-6.1-terra": ("25", "1.25", "125"),
}
Speed = Literal["default", "standard"]
Stage = Literal["map", "reduce", "direct"]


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


class Execution(SummaryResponse[TokenCounts]):
    """Codex reply with optional usage from the CLI event stream."""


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


AttemptID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
CreditValue = Annotated[str, StringConstraints(max_length=64, pattern=r"^[0-9]+(\.[0-9]+)?$")]


class _SavedPrice(Contract):
    credits: CreditValue
    rate_source: Literal["https://developers.openai.com/codex/pricing#token-rates"]
    rate_snapshot: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    per_million_input: CreditValue
    per_million_cached_input: CreditValue
    per_million_output: CreditValue


class _SavedTokens(TokenCounts, frozen=True):
    uncached_input_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class _SavedReceipt(Contract):
    receipt_version: Literal["1.0"]
    request_id: AttemptID
    stage: Stage
    chunk: Annotated[str, StringConstraints(pattern=r"^c[0-9]{3}$")] | None
    requested_model: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{0,99}$")]
    provider_model: None
    effort: Literal["low", "medium", "high", "xhigh"]
    requested_speed: Speed
    provider_speed: None
    started_at: Annotated[str, StringConstraints(pattern=r"^[0-9T:+.-]{1,40}$")]
    state: Literal["started", "response_received", "failed"]
    elapsed_ms: int | None = Field(ge=0)
    tokens: _SavedTokens | None
    reference_price: _SavedPrice | None
    billing_mode: Literal["included_only_operator_asserted"]


def _receipt_ids(directory: Path, after: str | None = None) -> list[str]:
    if not os.path.lexists(directory):
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise SummaryError("Usage receipt store must be a real directory")
    ids: list[str] = []
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index >= 4096:
                raise SummaryError("Too many entries in the usage receipt directory")
            if re.fullmatch(r"[0-9a-f]{32}\.json", entry.name):
                attempt_id = entry.name[:-5]
                if after is None or attempt_id > after:
                    ids.append(attempt_id)
    ids.sort()
    return ids


def _read_receipt(directory: Path, attempt_id: str) -> _SavedReceipt:
    saved = parse_json(_SavedReceipt, read_bounded(directory / f"{attempt_id}.json", 8192))
    counts = saved.tokens
    if (
        saved.request_id != attempt_id
        or (
            counts is not None
            and (
                counts.cached_input_tokens > counts.input_tokens
                or counts.uncached_input_tokens != counts.input_tokens - counts.cached_input_tokens
                or counts.total_tokens != counts.input_tokens + counts.output_tokens
                or (counts.reasoning_output_tokens or 0) > counts.output_tokens
            )
        )
        or (counts is None and saved.reference_price is not None)
    ):
        raise JSONInputError("Inconsistent receipt")
    return saved


def unresolved_attempt(task: Path, completed_maps: set[str]) -> bool:
    """Conservatively stop if a recorded request lacks a corresponding validated result."""
    directory = task / "codex-usage"
    for attempt_id in _receipt_ids(directory):
        saved = _read_receipt(directory, attempt_id)
        if saved.stage != "map" or saved.chunk not in completed_maps:
            return True
    return False


def usage_page(task: Path, *, limit: int, after: str | None = None) -> dict[str, object]:
    """List bounded local receipts, never querying an account or exposing raw output."""
    if not 1 <= limit <= 64 or (after is not None and not re.fullmatch(r"[0-9a-f]{32}", after)):
        raise SummaryError("Invalid usage page limit or cursor")
    directory = task / "codex-usage"
    ids = _receipt_ids(directory, after)
    attempts = []
    for attempt_id in ids[:limit]:
        try:
            saved = _read_receipt(directory, attempt_id)
        except (OSError, JSONInputError):
            attempts.append({"request_id": attempt_id, "state": "invalid_receipt"})
        else:
            attempts.append(saved.model_dump())
    return {"attempts": attempts, "next_after": ids[limit - 1] if len(ids) > limit else None}


def latest_usage(task: Path) -> dict[str, object] | None:
    """Project the most recently updated local receipt; do not sum attempts or infer charges."""
    directory = task / "codex-usage"
    ids = _receipt_ids(directory)
    if not ids:
        return None
    attempt_id = max(ids, key=lambda key: (directory / f"{key}.json").lstat().st_mtime_ns)
    saved = _read_receipt(directory, attempt_id)
    counts = saved.tokens
    return {
        "stage": saved.stage,
        "chunk": saved.chunk,
        "requested_model": saved.requested_model,
        "effort": saved.effort,
        "requested_speed": saved.requested_speed,
        "elapsed_ms": saved.elapsed_ms,
        "state": saved.state,
        # Decimal strings keep exact counts beyond the JavaScript Number range.
        "tokens": None
        if counts is None
        else {
            "input": str(counts.input_tokens),
            "cached_input": str(counts.cached_input_tokens),
            "output": str(counts.output_tokens),
            "total": str(counts.total_tokens),
        },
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
