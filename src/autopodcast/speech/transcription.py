"""Local-file transcription orchestration and non-overwriting publication."""

import logging
import os
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from autopodcast.media.audio import AudioError, decode_pcm_chunks
from autopodcast.media.ingestion import IngestedFile, ingest_file
from autopodcast.speech.asr import (
    MAX_SEGMENTS,
    MAX_TRANSCRIPT_CHARS,
    ASRBackend,
    ASRBackendError,
    ASRResultError,
    ASRSegment,
    transcribe_pcm,
)
from autopodcast.speech.checkpoint import Checkpoint, CheckpointError
from autopodcast.speech.transcript import Transcript, TranscriptSegment
from autopodcast.storage.artifacts import publish_new_file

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
    contents = transcript.model_dump_json(indent=2, ensure_ascii=False) + "\n"
    try:
        publish_new_file(output, contents.encode("utf-8"))
    except FileExistsError:
        raise TranscriptionOutputError("Output already exists; choose a new path") from None
    except OSError:
        raise TranscriptionOutputError("Cannot publish transcript") from None


def transcribe_file(
    source: Path, output: Path, data_dir: Path, backend: ASRBackend
) -> tuple[IngestedFile, Transcript]:
    """Transcribe a local file, preserving the original two-value API."""
    result = transcribe_file_with_info(source, output, data_dir, backend)
    return result.audio, result.transcript


def _check_checkpoint_paths(checkpoint: Path, protected: tuple[Path, ...]) -> None:
    # SQLite and our advisory lock own these names; never let them alias data.
    for suffix in ("", ".lock", "-journal", "-wal", "-shm"):
        candidate = Path(str(checkpoint) + suffix)
        for path in protected:
            if candidate.resolve() == path.resolve():
                raise CheckpointError("Checkpoint or sidecar conflicts with input or output")
            try:
                if os.path.samefile(candidate, path):
                    raise CheckpointError("Checkpoint or sidecar conflicts with input or output")
            except FileNotFoundError:
                pass
    windows = (checkpoint.parent / "checkpoint-windows").resolve()
    for path in protected:
        if path.resolve() == windows or windows in path.resolve().parents:
            raise CheckpointError("Checkpoint windows conflict with input or output")


def transcribe_file_with_info(
    source: Path,
    output: Path,
    data_dir: Path,
    backend: ASRBackend,
    *,
    checkpoint_path: Path | None = None,
) -> TranscriptionResult:
    """Ingest, decode, transcribe and publish JSON without overwriting existing files.

    The data and output directories are trusted private directories. Decode is
    bounded in memory and is not an operating-system sandbox.
    """
    check_output_path(output)
    if output.resolve().parent == (data_dir / "audio").resolve():
        raise TranscriptionOutputError("Output must not be inside the audio storage directory")
    audio = ingest_file(source, data_dir, max_bytes=1024 * 1024 * 1024)
    return transcribe_stored_audio(
        audio, output, backend, checkpoint_path=checkpoint_path, original_source=source
    )


def transcribe_stored_audio(
    audio: IngestedFile,
    output: Path,
    backend: ASRBackend,
    *,
    checkpoint_path: Path | None = None,
    original_source: Path | None = None,
    check_stop: Callable[[], None] | None = None,
) -> TranscriptionResult:
    """Transcribe a verified stored copy in trusted private directories."""
    check_output_path(output)
    if output.resolve().parent == audio.path.parent.resolve():
        raise TranscriptionOutputError("Output must not be inside the audio storage directory")
    episode_id = f"sha256:{audio.sha256}"
    transcript_id = f"tr-{uuid4().hex}"
    model_id: str | None = None
    checkpoint: Checkpoint | None = None
    segments: list[TranscriptSegment] = []
    offset_ms = 0
    total_chars = 0

    def consume(pcm: bytes) -> None:
        nonlocal offset_ms, model_id, total_chars
        if check_stop is not None:
            check_stop()
        cached = checkpoint.get(pcm) if checkpoint is not None else None
        if cached is not None:
            if cached.episode_id != episode_id or cached.asr_model != backend.model_id:
                raise CheckpointError("Checkpoint window identity does not match")

            cached_segments = cached.segments

            class CachedBackend:
                @property
                def model_id(self) -> str:
                    return backend.model_id

                def transcribe(self, samples: bytes) -> Sequence[ASRSegment]:
                    return [ASRSegment(s.start_ms, s.end_ms, s.raw_text) for s in cached_segments]

            part = transcribe_pcm(
                pcm, CachedBackend(), episode_id=episode_id, transcript_id=transcript_id
            )
        else:
            part = transcribe_pcm(pcm, backend, episode_id=episode_id, transcript_id=transcript_id)
            if checkpoint is not None:
                checkpoint.put(pcm, part)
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

    try:
        if checkpoint_path is not None:
            protected: tuple[Path, ...] = (output, audio.path)
            if original_source is not None:
                protected += (original_source,)
            _check_checkpoint_paths(checkpoint_path, protected)
            key = getattr(backend, "checkpoint_key", None)
            if not isinstance(key, str) or not key or len(key) > 256:
                raise CheckpointError("Backend does not support checkpoint identity")
            checkpoint = Checkpoint(checkpoint_path, audio.sha256, key)
        try:
            decode_info = decode_pcm_chunks(audio.path, consume)
            if check_stop is not None:
                check_stop()
            if checkpoint is not None:
                checkpoint.finish()
            if not decode_info.duration_checked:
                _LOG.warning(
                    "Audio duration metadata unavailable; completeness could not be checked"
                )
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
        finally:
            if checkpoint is not None:
                checkpoint.close()
    except (OSError, sqlite3.Error):
        raise CheckpointError("Checkpoint storage failed") from None
