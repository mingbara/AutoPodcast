"""Local-file transcription orchestration and non-overwriting publication."""

import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from autopodcast.asr import (
    MAX_SEGMENTS,
    MAX_TRANSCRIPT_CHARS,
    ASRBackend,
    ASRBackendError,
    ASRResultError,
    transcribe_pcm,
)
from autopodcast.audio import AudioError, decode_pcm_chunks
from autopodcast.ingestion import IngestedFile, ingest_file
from autopodcast.transcript import Transcript, TranscriptSegment

_LOG = logging.getLogger(__name__)


class TranscriptionOutputError(ValueError):
    """The transcript could not be safely published."""


@dataclass(frozen=True)
class TranscriptionResult:
    audio: IngestedFile
    transcript: Transcript
    duration_checked: bool


def check_output_path(output: Path) -> None:
    """Reject an existing output and require a trusted, existing parent directory."""
    if not output.name or not output.parent.is_dir():
        raise TranscriptionOutputError("Output parent directory must already exist")
    if os.path.lexists(output):
        raise TranscriptionOutputError("Output already exists; choose a new path")


def _publish(output: Path, transcript: Transcript) -> None:
    """Write a private temporary file then atomically link without replacing data."""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, delete=False
        ) as f:
            temp_path = Path(f.name)
            f.write(transcript.model_dump_json(indent=2, ensure_ascii=False))
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.link(temp_path, output)
    except FileExistsError:
        raise TranscriptionOutputError("Output already exists; choose a new path") from None
    except OSError:
        raise TranscriptionOutputError("Cannot publish transcript") from None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                # May leave a private temporary file; do not mask the primary outcome.
                _LOG.warning(
                    "Transcript temporary file cleanup failed; manual cleanup may be required"
                )


def transcribe_file(
    source: Path, output: Path, data_dir: Path, backend: ASRBackend
) -> tuple[IngestedFile, Transcript]:
    """Transcribe a local file, preserving the original two-value API."""
    result = transcribe_file_with_info(source, output, data_dir, backend)
    return result.audio, result.transcript


def transcribe_file_with_info(
    source: Path, output: Path, data_dir: Path, backend: ASRBackend
) -> TranscriptionResult:
    """Ingest, decode, transcribe and publish JSON without overwriting existing files.

    The data and output directories are trusted private directories. Decode is
    bounded in memory and is not an operating-system sandbox.
    """
    check_output_path(output)
    audio = ingest_file(source, data_dir, max_bytes=1024 * 1024 * 1024)
    episode_id = f"sha256:{audio.sha256}"
    transcript_id = f"tr-{uuid4().hex}"
    model_id: str | None = None
    segments: list[TranscriptSegment] = []
    offset_ms = 0
    total_chars = 0

    def consume(pcm: bytes) -> None:
        nonlocal offset_ms, model_id, total_chars
        part = transcribe_pcm(pcm, backend, episode_id=episode_id, transcript_id=transcript_id)
        if model_id is None:
            model_id = part.asr_model
        elif model_id != part.asr_model:
            raise ASRBackendError("ASR backend model changed during transcription")
        for segment in part.segments:
            total_chars += len(segment.raw_text)
            if len(segments) >= MAX_SEGMENTS:
                raise ASRResultError("ASR backend returned too many segments")
            if total_chars > MAX_TRANSCRIPT_CHARS:
                raise ASRResultError("ASR backend returned too much text")
            segments.append(
                TranscriptSegment(
                    id=f"segment-{len(segments) + 1}",
                    start_ms=offset_ms + segment.start_ms,
                    end_ms=offset_ms + segment.end_ms,
                    raw_text=segment.raw_text,
                )
            )
        offset_ms += len(pcm) // 32

    decode_info = decode_pcm_chunks(audio.path, consume)
    if not decode_info.duration_checked:
        _LOG.warning("Audio duration metadata unavailable; completeness could not be checked")
    if model_id is None:
        raise AudioError("Audio decoding produced no PCM windows")
    transcript = Transcript(
        schema_version="1.0",
        episode_id=episode_id,
        transcript_id=transcript_id,
        asr_model=model_id,
        segments=segments,
    )
    _publish(output, transcript)
    return TranscriptionResult(audio, transcript, decode_info.duration_checked)
