"""Versioned manual summary contract and local evidence resolution."""

import unicodedata
from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
)
from pydantic.json_schema import SkipJsonSchema

from autopodcast.speech.transcript import Transcript

Text = Annotated[str, StringConstraints(min_length=1, max_length=16384, pattern=r"\S")]
ID = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"\S")]
IDs = Annotated[list[ID], Field(min_length=1, max_length=256)]
Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
TaskID = Annotated[str, StringConstraints(pattern=r"^task_[0-9a-f]{32}$")]
Language = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z]{2,8}(-[a-zA-Z0-9]{1,8}){0,3}$")]


class SummaryError(ValueError):
    """Safe diagnostic that never contains transcript or response payloads."""


class QuoteMismatch(SummaryError):
    def __init__(self, index: int) -> None:
        self.index = index
        super().__init__(
            f"Quote not found in cited raw segment: "
            f"quotes[{index}].quote does not match quotes[{index}].segment_ids[0]"
        )


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Manifest(Contract):
    schema_version: Literal["2.0"]
    prompt_version: Literal["manual-2"]
    task_id: TaskID
    episode_id: ID
    transcript_id: ID
    transcript_hash: Hash
    language: Language
    chunk_ids: IDs


class Coverage(Contract):
    status: Literal["complete", "partial"]
    chunk_ids: IDs


class Cited(Contract):
    segment_ids: IDs


class Point(Cited):
    text: Text


CitedParagraphs = Annotated[list[Point], Field(min_length=1)]


class Chapter(Cited):
    title: Text
    summary: Text


class Concept(Cited):
    term: Text
    source_explanation: Text
    ai_context: Text | None


class Claim(Contract):
    speaker: Text | None
    claim: Text
    evidence_segment_ids: IDs
    verification_status: Literal["speaker_claim", "unverified", "inference"]


SingleSegment = Annotated[list[ID], Field(min_length=1, max_length=1)]


class QuoteSelection(Cited):
    segment_ids: SingleSegment
    translation: Text | None


class Quote(Cited):
    # Require an independently locatable verbatim excerpt from one raw segment.
    segment_ids: SingleSegment
    quote: Text
    # Keep previously issued manual and Codex schemas and untranslated JSON byte-stable.
    translation: SkipJsonSchema[Text | None] = None

    @model_serializer(mode="wrap")
    def serialize_quote(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        fields: dict[str, object] = handler(self)
        if self.translation is None:
            fields.pop("translation", None)
        return fields


class SummaryFields[Q: Cited](Contract):
    schema_version: Literal["2.0"]
    task_id: TaskID
    episode_id: ID
    transcript_hash: Hash
    coverage: Coverage
    language: Language
    tldr: CitedParagraphs
    executive_summary: CitedParagraphs
    detailed_summary: CitedParagraphs
    chapters: list[Chapter]
    key_points: CitedParagraphs
    concepts: list[Concept]
    claims: list[Claim]
    quotes: list[Q]
    references: list[Point]
    critical_analysis: list[Point]
    actionable_insights: list[Point]
    open_questions: list[Point]

    def citations(self) -> Iterator[list[str]]:
        for section in (
            self.tldr,
            self.executive_summary,
            self.detailed_summary,
            self.chapters,
            self.key_points,
            self.concepts,
            self.quotes,
            self.references,
            self.critical_analysis,
            self.actionable_insights,
            self.open_questions,
        ):
            for entry in section:
                yield entry.segment_ids
        for claim in self.claims:
            yield claim.evidence_segment_ids


class Summary(SummaryFields[Quote]):
    pass


class SelectionSummary(SummaryFields[QuoteSelection]):
    """Gateway wire format. Original words are never requested from the model."""


class Location(Contract):
    segment_id: ID
    start_ms: int
    end_ms: int


class ValidatedSummary(Contract):
    summary: Summary
    locations: list[Location]


def _normal(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def resolve(manifest: Manifest, summary: Summary, transcript: Transcript) -> ValidatedSummary:
    """Resolve against the locally hash-verified original, not returned timestamps."""
    if (summary.task_id, summary.episode_id, summary.transcript_hash, summary.language) != (
        manifest.task_id,
        manifest.episode_id,
        manifest.transcript_hash,
        manifest.language,
    ):
        raise SummaryError("Response does not match task, episode, transcript hash or language")
    covered = summary.coverage.chunk_ids
    if (
        summary.coverage.status != "complete"
        or len(covered) != len(manifest.chunk_ids)
        or set(covered) != set(manifest.chunk_ids)
    ):
        raise SummaryError("Expected complete coverage of exactly the task chunks")
    segments = {s.id: s for s in transcript.segments}
    cited: set[str] = set()
    for ids in summary.citations():
        if len(set(ids)) != len(ids) or any(i not in segments for i in ids):
            raise SummaryError("Unknown or duplicate evidence segment ID")
        cited.update(ids)
    normalized: dict[str, str] = {}
    for index, quote in enumerate(summary.quotes):
        source = quote.segment_ids[0]
        if source not in normalized:
            normalized[source] = _normal(segments[source].raw_text)
        excerpt = _normal(quote.quote)
        if not excerpt or excerpt not in normalized[source]:
            raise QuoteMismatch(index)
    return ValidatedSummary(
        summary=summary,
        locations=[
            Location(segment_id=s.id, start_ms=s.start_ms, end_ms=s.end_ms)
            for s in transcript.segments
            if s.id in cited
        ],
    )
