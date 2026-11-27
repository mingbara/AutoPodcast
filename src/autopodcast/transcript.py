"""Versioned transcript interchange contract.

Raw transcript immutability is enforced by the future persistence layer, not by
these in-memory models. Timestamps are integer milliseconds from audio start.
"""

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(min_length=1)]
Milliseconds = Annotated[int, Field(ge=0, strict=True)]


class TranscriptSegment(BaseModel):
    """One source segment, with optional corrections kept separate from raw text."""

    model_config = ConfigDict(extra="forbid")

    id: Identifier
    start_ms: Milliseconds
    end_ms: Milliseconds
    speaker: str | None = None
    raw_text: str
    cleaned_text: str | None = None
    # The spec does not yet define a word-level contract. Preserve word objects
    # without claiming to validate their content or calculate timing from them.
    words: list[dict[str, Any]] = Field(default_factory=list)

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
