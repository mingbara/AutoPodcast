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
