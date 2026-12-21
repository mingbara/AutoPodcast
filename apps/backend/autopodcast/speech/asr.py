"""Model-independent, in-memory ASR contract for short 16 kHz PCM audio.

The caller supplies a trusted backend. This module does not load a model or
provide an operating-system network or process sandbox.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from autopodcast.speech.transcript import Transcript, TranscriptSegment

MAX_PCM_BYTES = 64 * 1024 * 1024
MAX_SEGMENTS = 10_000
MAX_IDENTIFIER_CHARS = 256
MAX_SEGMENT_CHARS = 100_000
MAX_TRANSCRIPT_CHARS = 1_000_000
_BYTES_PER_MILLISECOND = 32  # 16000 samples/s, mono, signed 16-bit PCM.


class ASRError(ValueError):
    """Base error for ASR input, backend, and result failures."""


class ASRInputError(ASRError):
    """The input audio or transcript identifiers are invalid."""


class ASRBackendError(ASRError):
    """The backend could not produce a result or identify its model."""


class ASRResultError(ASRError):
    """The backend returned a result that cannot be represented safely."""


@dataclass(frozen=True)
class ASRSegment:
    """Raw backend output in integer milliseconds relative to audio start."""

    start_ms: int
    end_ms: int
    raw_text: str


def _valid_text(value: object, *, max_chars: int, allow_blank: bool = False) -> bool:
    if type(value) is not str or len(value) > max_chars or (not allow_blank and not value.strip()):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


class ASRBackend(Protocol):
    """Trusted in-process backend; the contract itself does not restrict egress."""

    @property
    def model_id(self) -> str:
        """Identify the model used for the result."""
        ...

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        """Recognize mono 16 kHz signed 16-bit little-endian PCM."""
        ...


def transcribe_pcm(
    pcm: bytes, backend: ASRBackend, *, episode_id: str, transcript_id: str
) -> Transcript:
    """Validate short PCM and backend results and return an in-memory transcript.

    Empty segment lists are valid (e.g. no detected speech). No text is cleaned,
    translated, persisted, or logged. Results are all-or-nothing on failure.
    """
    if type(pcm) is not bytes or not pcm or len(pcm) % 2 or len(pcm) > MAX_PCM_BYTES:
        raise ASRInputError("Expected non-empty 16-bit PCM within the size limit")
    if not all(
        _valid_text(value, max_chars=MAX_IDENTIFIER_CHARS) for value in (episode_id, transcript_id)
    ):
        raise ASRInputError("Episode and transcript identifiers must be non-empty UTF-8 strings")

    try:
        model_id = backend.model_id
    except Exception:
        raise ASRBackendError("ASR backend model identifier is unavailable") from None
    if not _valid_text(model_id, max_chars=MAX_IDENTIFIER_CHARS):
        raise ASRBackendError("ASR backend model identifier is invalid")

    try:
        segments = backend.transcribe(pcm)
    except Exception:
        raise ASRBackendError("ASR backend failed") from None
    if not isinstance(segments, Sequence) or isinstance(segments, (str, bytes)):
        raise ASRResultError("ASR backend must return a sequence of segments")
    try:
        count = len(segments)
    except Exception:
        raise ASRBackendError("ASR backend result is unavailable") from None
    if count > MAX_SEGMENTS:
        raise ASRResultError("ASR backend returned too many segments")

    result: list[TranscriptSegment] = []
    last_start = -1
    total_text_chars = 0
    for index in range(count):
        try:
            segment = segments[index]
        except Exception:
            raise ASRBackendError("ASR backend result is unavailable") from None
        if (
            type(segment) is not ASRSegment
            or type(segment.start_ms) is not int
            or type(segment.end_ms) is not int
            or not _valid_text(segment.raw_text, max_chars=MAX_SEGMENT_CHARS, allow_blank=True)
            or segment.start_ms < 0
            or segment.start_ms < last_start
            or segment.end_ms < segment.start_ms
            or segment.end_ms * _BYTES_PER_MILLISECOND > len(pcm)
        ):
            raise ASRResultError("ASR backend returned an invalid segment")
        total_text_chars += len(segment.raw_text)
        if total_text_chars > MAX_TRANSCRIPT_CHARS:
            raise ASRResultError("ASR backend returned too much text")
        result.append(
            TranscriptSegment(
                id=f"segment-{index + 1}",
                start_ms=segment.start_ms,
                end_ms=segment.end_ms,
                raw_text=segment.raw_text,
            )
        )
        last_start = segment.start_ms

    return Transcript(
        schema_version="1.0",
        episode_id=episode_id,
        transcript_id=transcript_id,
        asr_model=model_id,
        segments=result,
    )
