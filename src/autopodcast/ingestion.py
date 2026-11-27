"""Local file ingestion into a content-addressed store.

This module copies bytes only: it does not inspect or decode media. The data
root must be a trusted, private directory controlled by the current user.
"""

import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

_CHUNK_SIZE = 1024 * 1024


class IngestionError(Exception):
    """A file could not be safely ingested."""


@dataclass(frozen=True)
class IngestedFile:
    sha256: str
    size_bytes: int
    path: Path
    reused: bool


def _open_regular(path: Path) -> BinaryIO:
    # O_NONBLOCK prevents a FIFO from hanging before fstat can reject it.
    # O_NOFOLLOW rejects final-component symlinks on supported Linux systems.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IngestionError("input must be a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _verify_existing(path: Path, digest: str, expected_size: int) -> None:
    try:
        with _open_regular(path) as stored:
            size = 0
            hasher = hashlib.sha256()
            while chunk := stored.read(_CHUNK_SIZE):
                size += len(chunk)
                if size > expected_size:
                    raise IngestionError("existing stored file has incorrect content")
                hasher.update(chunk)
            if size != expected_size or hasher.hexdigest() != digest:
                raise IngestionError("existing stored file has incorrect content")
    except OSError as exc:
        raise IngestionError("cannot safely verify existing stored file") from exc


def ingest_file(source: Path, data_dir: Path, *, max_bytes: int) -> IngestedFile:
    """Copy a regular file atomically, never replacing existing stored content.

    The size limit applies during copying even if the source grows. Existing
    files are verified before reuse. Failed copies leave no published artifact.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    temp_path: Path | None = None
    try:
        with _open_regular(source) as incoming:
            initial = os.fstat(incoming.fileno())
            if initial.st_size == 0:
                raise IngestionError("input file is empty")
            if initial.st_size > max_bytes:
                raise IngestionError("input file exceeds the size limit")

            audio_dir = data_dir / "audio"
            audio_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if audio_dir.is_symlink() or not audio_dir.is_dir():
                raise IngestionError("audio storage must be a real directory")

            hasher = hashlib.sha256()
            size = 0
            with tempfile.NamedTemporaryFile(mode="wb", dir=audio_dir, delete=False) as temp:
                temp_path = Path(temp.name)
                while chunk := incoming.read(_CHUNK_SIZE):
                    size += len(chunk)
                    if size > max_bytes:
                        raise IngestionError("input file exceeds the size limit")
                    hasher.update(chunk)
                    temp.write(chunk)
                temp.flush()
                os.fsync(temp.fileno())

            final_stat = os.fstat(incoming.fileno())
            if (
                size != initial.st_size
                or final_stat.st_size != initial.st_size
                or final_stat.st_mtime_ns != initial.st_mtime_ns
                or final_stat.st_ctime_ns != initial.st_ctime_ns
            ):
                raise IngestionError("input file changed during ingestion")

            digest = hasher.hexdigest()
            destination = audio_dir / digest
            try:
                # A hard link publishes without replacing a concurrent writer's
                # file; temporary and destination are on the same filesystem.
                os.link(temp_path, destination)
                reused = False
            except FileExistsError:
                _verify_existing(destination, digest, size)
                reused = True
            return IngestedFile(digest, size, destination, reused)
    except OSError as exc:
        raise IngestionError(f"file ingestion failed: {exc.strerror or 'I/O error'}") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
