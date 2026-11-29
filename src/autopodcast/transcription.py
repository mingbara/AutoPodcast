"""Local-file transcription orchestration and non-overwriting publication."""

import logging
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from autopodcast.asr import ASRBackend, transcribe_pcm
from autopodcast.audio import decode_pcm
from autopodcast.ingestion import IngestedFile, ingest_file
from autopodcast.transcript import Transcript

_LOG = logging.getLogger(__name__)


class TranscriptionOutputError(ValueError):
    """The transcript could not be safely published."""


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
    """Ingest, decode, transcribe and publish JSON without overwriting existing files.

    The data and output directories are trusted private directories. Decode is
    bounded in memory and is not an operating-system sandbox.
    """
    check_output_path(output)
    audio = ingest_file(source, data_dir, max_bytes=1024 * 1024 * 1024)
    pcm = decode_pcm(audio.path)
    transcript = transcribe_pcm(
        pcm, backend, episode_id=f"sha256:{audio.sha256}", transcript_id=f"tr-{uuid4().hex}"
    )
    _publish(output, transcript)
    return audio, transcript
