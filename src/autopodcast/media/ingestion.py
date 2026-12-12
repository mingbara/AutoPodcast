"""Local file ingestion into a content-addressed store.

This module copies bytes only: it does not inspect or decode media. The data
root must be a trusted, private directory controlled by the current user.
"""

import hashlib
import logging
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, BinaryIO

_CHUNK_SIZE = 1024 * 1024
_LOG = logging.getLogger(__name__)


class IngestionError(Exception):
    """A file could not be safely ingested."""


@dataclass(frozen=True)
class IngestedFile:
    sha256: str
    size_bytes: int
    path: Path
    reused: bool
    cleanup_warning: bool = False


def _open_regular(path: Path, *, dir_fd: int | None = None) -> BinaryIO:
    # O_NONBLOCK prevents a FIFO from hanging before fstat can reject it.
    # O_NOFOLLOW rejects final-component symlinks on supported Linux systems.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IngestionError("input must be a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _open_verified(
    path: Path, digest: str, expected_size: int, *, dir_fd: int | None = None
) -> Iterator[BinaryIO]:
    with ExitStack() as stack:
        try:
            stored = stack.enter_context(_open_regular(path, dir_fd=dir_fd))
            initial = os.fstat(stored.fileno())
            if initial.st_size != expected_size:
                raise IngestionError("existing stored file has incorrect content")
            try:
                verified = _hash_source(stored, expected_size)
                current = os.fstat(stored.fileno())
                # Removing the publisher's temporary link changes ctime.
                # Verify again on the same descriptor after that transition.
                if (
                    initial.st_nlink == 2
                    and current.st_nlink == 1
                    and current.st_size == initial.st_size
                    and current.st_mtime_ns == initial.st_mtime_ns
                    and verified == (digest, expected_size)
                ):
                    initial = current
                    stored.seek(0)
                    verified = _hash_source(stored, expected_size)
                    current = os.fstat(stored.fileno())
                    destination = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
                    if not os.path.samestat(current, destination):
                        raise IngestionError("stored file was replaced")
                _check_metadata(initial, current, verified[1])
            except IngestionError:
                raise IngestionError("existing stored file has incorrect content") from None
            if verified != (digest, expected_size):
                raise IngestionError("existing stored file has incorrect content")
            stored.seek(0)
        except OSError as exc:
            raise IngestionError("cannot safely verify existing stored file") from exc
        yield stored


def _verify_existing(path: Path, digest: str, expected_size: int) -> None:
    with _open_verified(path, digest, expected_size):
        pass


def _check_source(incoming: BinaryIO, initial: os.stat_result, size: int) -> None:
    _check_metadata(initial, os.fstat(incoming.fileno()), size)


def _check_metadata(initial: os.stat_result, current: os.stat_result, size: int) -> None:
    if (
        size != initial.st_size
        or current.st_size != initial.st_size
        or current.st_mtime_ns != initial.st_mtime_ns
        or current.st_ctime_ns != initial.st_ctime_ns
    ):
        raise IngestionError("input file changed during ingestion")


def _hash_source(
    incoming: BinaryIO, max_bytes: int, output: IO[bytes] | None = None
) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    while chunk := incoming.read(_CHUNK_SIZE):
        size += len(chunk)
        if size > max_bytes:
            raise IngestionError("input file exceeds the size limit")
        hasher.update(chunk)
        if output is not None:
            output.write(chunk)
    return hasher.hexdigest(), size


def _stored_audio_path(data_dir: Path, digest: str) -> Path:
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise IngestionError("invalid stored audio digest")
    root = data_dir / "audio"
    if root.is_symlink() or not root.is_dir():
        raise IngestionError("audio storage must be a real directory")
    return root / digest


@contextmanager
def open_stored_audio(data_dir: Path, digest: str, size: int) -> Iterator[BinaryIO]:
    """Return the same open descriptor checked by a point-in-time verification."""
    path = _stored_audio_path(data_dir, digest)
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise IngestionError("audio storage must be a real directory") from None
    try:
        with _open_verified(Path(path.name), digest, size, dir_fd=directory) as stored:
            yield stored
    finally:
        os.close(directory)


def load_stored_audio(data_dir: Path, digest: str, size: int) -> IngestedFile:
    """Verify a stored copy identified by a trusted local manifest."""
    path = _stored_audio_path(data_dir, digest)
    _verify_existing(path, digest, size)
    return IngestedFile(digest, size, path, reused=True)


def ingest_file(source: Path, data_dir: Path, *, max_bytes: int) -> IngestedFile:
    """Hash first to reuse existing files without allocating a temporary copy.

    For new files, hash again while copying and reject a changed source before
    publishing. Cleanup failures are warned about without changing the outcome.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    temp_path: Path | None = None
    cleanup_warning = False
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

            digest, size = _hash_source(incoming, max_bytes)
            _check_source(incoming, initial, size)
            destination = audio_dir / digest
            try:
                destination.lstat()
            except FileNotFoundError:
                exists = False
            else:
                exists = True
            if not exists:
                incoming.seek(0)
                with tempfile.NamedTemporaryFile(mode="wb", dir=audio_dir, delete=False) as temp:
                    temp_path = Path(temp.name)
                    copied_digest, copied_size = _hash_source(incoming, max_bytes, temp.file)
                    temp.flush()
                    os.fsync(temp.fileno())
                _check_source(incoming, initial, copied_size)
                if copied_digest != digest:
                    raise IngestionError("input file changed during ingestion")
                try:
                    # Hard-link publication never replaces a concurrent writer.
                    os.link(temp_path, destination)
                    reused = False
                except FileExistsError:
                    _verify_existing(destination, digest, size)
                    reused = True
            else:
                _verify_existing(destination, digest, size)
                _check_source(incoming, initial, size)
                reused = True
            result = IngestedFile(digest, size, destination, reused)
    except OSError as exc:
        raise IngestionError(f"file ingestion failed: {exc.strerror or 'I/O error'}") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                cleanup_warning = True
                _LOG.warning("Temporary file cleanup failed; manual cleanup may be required")
    return replace(result, cleanup_warning=cleanup_warning)
