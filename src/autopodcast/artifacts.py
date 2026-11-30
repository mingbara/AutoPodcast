"""Publish complete local artifacts into a trusted private directory."""

import logging
import os
import tempfile
from pathlib import Path

_LOG = logging.getLogger(__name__)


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
