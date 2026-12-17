"""Immutable summary inputs and one-shot execution for an already approved request."""

from dataclasses import dataclass, field
from typing import Protocol


class ProviderError(ValueError):
    """A safe diagnostic without credentials, raw output or transcript content."""


@dataclass(frozen=True)
class SummaryRequest:
    prompt: bytes = field(repr=False)
    schema: bytes = field(repr=False)

    @property
    def size_bytes(self) -> int:
        return len(self.prompt) + len(self.schema)


@dataclass(frozen=True)
class SummaryResponse[Usage]:
    response: bytes = field(repr=False)
    tokens: Usage | None = None


class SummaryProvider[Settings, Usage](Protocol):
    def execute(
        self, request: bytes, schema: bytes, settings: Settings
    ) -> bytes | SummaryResponse[Usage]: ...


def execute_once[Settings, Usage](
    provider: SummaryProvider[Settings, Usage], request: SummaryRequest, settings: Settings
) -> SummaryResponse[Usage]:
    """Dispatch once after caller consent. Bare replies have unknown usage."""
    result = provider.execute(request.prompt, request.schema, settings)
    if isinstance(result, SummaryResponse):
        return result
    return SummaryResponse(result)
