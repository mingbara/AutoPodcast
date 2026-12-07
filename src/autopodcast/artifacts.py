"""Publish complete local artifacts into a trusted private directory."""

import ctypes
import logging
import os
import tempfile
from pathlib import Path

_LOG = logging.getLogger(__name__)


def rename_new_directory(source: Path, destination: Path) -> None:
    """Publish an already staged directory atomically, never replacing an entry."""
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        rename = libc.renameat2
    except AttributeError:
        raise OSError("Atomic package publication requires Linux renameat2") from None
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def publish_new_directory(path: Path, files: dict[str, bytes]) -> None:
    with tempfile.TemporaryDirectory(prefix=".package-", dir=path.parent) as temporary:
        staging = Path(temporary) / "package"
        staging.mkdir(mode=0o700)
        for name, contents in files.items():
            with (staging / name).open("xb") as stream:
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
        rename_new_directory(staging, path)


def replace_local_file(output: Path, contents: bytes) -> None:
    """Atomically replace mutable metadata in a trusted directory, not its target."""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as f:
            temp_path = Path(f.name)
            f.write(contents)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, output)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def publish_new_file(output: Path, contents: bytes) -> None:
    """Atomically link a private file without replacing any existing directory entry."""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as f:
            temp_path = Path(f.name)
            f.write(contents)
            f.flush()
            os.fsync(f.fileno())
        os.link(temp_path, output)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                # Cleanup failure must not hide a successful link or the primary error.
                _LOG.warning(
                    "Artifact temporary file cleanup failed; manual cleanup may be required"
                )
