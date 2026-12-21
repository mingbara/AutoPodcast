"""Private Gateway receipts readable without the optional HTTP dependency."""

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from autopodcast.storage.json_input import JSONInputError, parse_json, read_bounded

Count = Annotated[int, Field(ge=0, le=2**63 - 1)]
Stage = Literal["direct", "map", "reduce"]
Format = Literal["json_schema", "json_object", "text"]
MODEL_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,199}$"
ModelName = Annotated[str, Field(pattern=MODEL_PATTERN)]


class GatewayUsage(BaseModel, frozen=True):
    prompt_tokens: Count | None = None
    completion_tokens: Count | None = None
    total_tokens: Count | None = None


class GatewayReceipt(BaseModel, frozen=True, extra="forbid"):
    provider: Literal["gateway"] = "gateway"
    task_id: str
    stage: Stage
    chunk: str | None
    requested_model: ModelName
    response_format: Format
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: Literal["started", "delivery_unknown", "response_received"] = "started"
    reported_model: ModelName | None = None
    tokens: GatewayUsage | None = None
    duration_ms: Count | None = None
    cost: None = None
    openai_reserved_tokens: Count | None = None

    def encoded(self) -> bytes:
        # Older releases forbid unknown receipt fields, including null fields.
        omit = {"openai_reserved_tokens"} if self.openai_reserved_tokens is None else set()
        return self.model_dump_json(exclude=omit).encode()

    @property
    def filename(self) -> str:
        return f"{self.chunk or self.stage}.json"


def gateway_pending(task: Path, completed_maps: set[str]) -> bool:
    """Only a revalidated map can clear an attempt while the final result is absent."""
    directory = task / "gateway-usage"
    try:
        if not os.path.lexists(directory):
            return False
        if directory.is_symlink() or not directory.is_dir():
            return True
        expected = {f"{chunk}.json" for chunk in completed_maps}
        for entry in directory.iterdir():
            if entry.name not in expected or entry.is_symlink() or not entry.is_file():
                return True
            saved = parse_json(GatewayReceipt, read_bounded(entry, 8192))
            if saved.task_id != task.name or saved.stage != "map" or saved.filename != entry.name:
                return True
    except (JSONInputError, OSError):
        return True
    return False


def latest_gateway_usage(task: Path) -> dict[str, object] | None:
    """Project a single private receipt without sending raw content or hashes to the UI."""
    directory = task / "gateway-usage"
    try:
        if not os.path.lexists(directory):
            return None
        if directory.is_symlink():
            raise JSONInputError("Invalid receipt directory")
        latest = max(directory.iterdir(), key=lambda p: p.lstat().st_mtime_ns, default=None)
        if latest is None:
            return None
        receipt = parse_json(GatewayReceipt, read_bounded(latest, 8192))
        if receipt.task_id != task.name or receipt.filename != latest.name:
            raise JSONInputError("Invalid Gateway receipt")
        return {
            "stage": receipt.stage,
            "chunk": receipt.chunk,
            "state": receipt.state,
            "requested_model": receipt.requested_model,
            "elapsed_ms": receipt.duration_ms,
            "tokens": {
                key: str(value)
                for key, value in receipt.tokens.model_dump(exclude_none=True).items()
            }
            if receipt.tokens
            else {},
        }
    except (OSError, JSONInputError):
        return {"state": "unavailable"}


def openai_reserved(task: Path) -> int:
    """Charge previous paid attempts against the task budget even without usage."""
    directory = task / "gateway-usage"
    if not os.path.lexists(directory):
        return 0
    if directory.is_symlink() or not directory.is_dir():
        raise JSONInputError("Invalid usage directory")
    total = 0
    for entry in directory.iterdir():
        receipt = parse_json(GatewayReceipt, read_bounded(entry, 8192))
        if receipt.task_id != task.name or receipt.filename != entry.name:
            raise JSONInputError("Invalid Gateway receipt")
        if receipt.openai_reserved_tokens is not None:
            usage = receipt.tokens or GatewayUsage()
            total += max(
                receipt.openai_reserved_tokens,
                usage.total_tokens or 0,
                (usage.prompt_tokens or 0) + (usage.completion_tokens or 0),
            )
    return total


def episode_usage(task: Path, chunks: set[str]) -> dict[str, int | None]:
    """Sum reported fields independently. Never turn an unknown charge into zero."""
    directory = task / "gateway-usage"
    totals: dict[str, int | None] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    elapsed: int | None = 0
    count = 0
    if os.path.lexists(directory):
        if directory.is_symlink() or not directory.is_dir():
            raise JSONInputError("Invalid usage directory")
        for entry in directory.iterdir():
            receipt = parse_json(GatewayReceipt, read_bounded(entry, 8192))
            if (
                receipt.task_id != task.name
                or receipt.filename != entry.name
                or (
                    receipt.chunk not in chunks
                    if receipt.stage == "map"
                    else receipt.chunk is not None
                )
            ):
                raise JSONInputError("Invalid episode receipt")
            count += 1
            elapsed = (
                None
                if elapsed is None or receipt.duration_ms is None
                else elapsed + receipt.duration_ms
            )
            usage = receipt.tokens if receipt.state == "response_received" else None
            for key, previous in totals.items():
                value = getattr(usage, key, None)
                totals[key] = None if previous is None or value is None else previous + value
    return {"receipts": count, **totals, "duration_ms": elapsed, "cost": None}


def episode_estimate(duration_ms: int, requests: int) -> dict[str, int | str]:
    """Full-episode G8 extrapolation, independent of the operator's billing route."""
    # Standard uncached Luna price in tenths of a microdollar (2026-12-21).
    prompt = (duration_ms * 17944 + 450000) // 900000
    completion = (duration_ms * 10923 + 450000) // 900000
    units = prompt + 5 * completion
    seconds = (duration_ms + 999) // 1000
    return {
        "duration": f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}",
        "requests": requests,
        "tokens": prompt + completion,
        "luna_reference_usd": f"{units // 10000000}.{units % 10000000:07}",
    }
