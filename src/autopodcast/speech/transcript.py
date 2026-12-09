"""Versioned transcript interchange contract.

Raw transcript immutability is enforced by the future persistence layer, not by
these in-memory models. Timestamps are integer milliseconds from audio start.
"""

import math
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(min_length=1)]
Milliseconds = Annotated[int, Field(ge=0, strict=True)]


def _validate_json_metadata(value: object) -> None:
    """Reject metadata that cannot be represented as JSON without conversion."""
    active: set[int] = set()
    stack: list[tuple[object, bool]] = [(value, False)]
    while stack:
        item, leaving = stack.pop()
        if leaving:
            active.remove(id(item))
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("word metadata numbers must be finite")
        elif item is None or isinstance(item, str | bool | int):
            continue
        elif isinstance(item, list | dict):
            if id(item) in active:
                raise ValueError("word metadata must not contain cycles")
            active.add(id(item))
            stack.append((item, True))
            if isinstance(item, dict):
                if not all(isinstance(key, str) for key in item):
                    raise ValueError("word metadata object keys must be strings")
                stack.extend((child, False) for child in item.values())
            else:
                stack.extend((child, False) for child in item)
        else:
            raise ValueError("word metadata must contain only JSON values")


class TranscriptSegment(BaseModel):
    """One source segment, with optional corrections kept separate from raw text."""

    model_config = ConfigDict(extra="forbid")

    id: Identifier
    start_ms: Milliseconds
    end_ms: Milliseconds
    speaker: str | None = None
    raw_text: str
    cleaned_text: str | None = None
    # Word semantics remain unspecified, but values must be safe JSON.
    words: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("words", mode="before")
    @classmethod
    def validate_words(cls, value: object) -> object:
        _validate_json_metadata(value)
        return value

    @field_serializer("words")
    def serialize_words(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Nested values are mutable; validate again in case they changed.
        _validate_json_metadata(value)
        return value

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("segment ID must not be blank")
        return value

    @model_validator(mode="after")
    def validate_interval(self) -> "TranscriptSegment":
        if self.end_ms < self.start_ms:
            raise ValueError("end_ms must not precede start_ms")
        return self


class Transcript(BaseModel):
    """Transcript schema 1.0; segment identifiers are unique within this version."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    episode_id: Identifier
    transcript_id: Identifier
    asr_model: Identifier
    segments: list[TranscriptSegment]

    @field_validator("episode_id", "transcript_id", "asr_model")
    @classmethod
    def validate_identifiers(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("identifier must not be blank")
        return value

    @model_validator(mode="after")
    def validate_segment_ids(self) -> "Transcript":
        segment_ids = [segment.id for segment in self.segments]
        if len(segment_ids) != len(set(segment_ids)):
            raise ValueError("segment IDs must be unique within a transcript")
        return self
