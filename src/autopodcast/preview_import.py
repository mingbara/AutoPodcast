"""Bounded, opt-in browser import into a trusted private workspace directory."""

import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import BinaryIO
from urllib.parse import unquote

from pydantic import ValidationError

from autopodcast.episodes.episode import EpisodeError, _path, _stage_workspace, _workspace_lock
from autopodcast.episodes.episode_labels import EpisodeLabels
from autopodcast.storage.artifacts import rename_new_directory

MAX_IMPORT_BYTES = 256 * 1024 * 1024
IMPORT_READ_SECONDS = 300


class ImportFailure(ValueError):
    def __init__(self, status: HTTPStatus) -> None:
        super().__init__(status.phrase)
        self.status = status


def decode_title(value: str) -> str | None:
    """Decode optional display metadata, never a destination filename."""
    if len(value) > 1440 or not re.fullmatch(r"(?:[A-Za-z0-9_.!~*'()-]|%[0-9a-fA-F]{2})*", value):
        raise ImportFailure(HTTPStatus.BAD_REQUEST)
    try:
        return EpisodeLabels(title=unquote(value, errors="strict") or None).title
    except (UnicodeError, ValidationError):
        raise ImportFailure(HTTPStatus.BAD_REQUEST) from None


@dataclass(frozen=True)
class ImportReceipt:
    workspace: str
    inbox_moved: bool


class ImportInbox:
    def __init__(self, directory: Path) -> None:
        # Use the same ancestry, ownership and privacy rules as episode workspaces.
        self.root = _path(directory / "upload").parent
        with _workspace_lock(self.root) as fd:
            info = os.fstat(fd)
            self.identity = info.st_dev, info.st_ino
            if os.path.lexists(self.root / "episode.json"):
                raise EpisodeError("Use a dedicated private import directory, not a workspace")

    def receive(
        self,
        length: int,
        read_chunk: Callable[[int], bytes],
        sniff: Callable[[BinaryIO], str | None],
        *,
        title: str | None,
    ) -> ImportReceipt:
        """Stage a complete upload before creating any resumable episode workspace."""
        if not 1 <= length <= MAX_IMPORT_BYTES:
            raise ImportFailure(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        with _workspace_lock(self.root) as fd:
            self._check_root(os.fstat(fd))
            # Keep staging and its cleanup attached to the selected directory inode.
            root_ref = Path(f"/proc/self/fd/{fd}")
            with tempfile.TemporaryDirectory(prefix=".upload-", dir=root_ref) as temporary:
                source = Path(temporary) / "audio"
                digest = hashlib.sha256()
                remaining = length
                with source.open("x+b") as stream:
                    while remaining:
                        chunk = read_chunk(min(remaining, 64 * 1024))
                        if not chunk:
                            raise ImportFailure(HTTPStatus.BAD_REQUEST)
                        stream.write(chunk)
                        digest.update(chunk)
                        remaining -= len(chunk)
                    stream.seek(0)
                    if sniff(stream) is None:
                        raise ImportFailure(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                name = f"import-{digest.hexdigest()}"
                workspace = root_ref / name
                if os.path.lexists(workspace):
                    raise ImportFailure(HTTPStatus.CONFLICT)
                staging = Path(temporary) / "workspace"
                _stage_workspace(source, staging, "x-asr", "zh-TW", EpisodeLabels(title=title))
                if not self._root_is_selected():
                    raise ImportFailure(HTTPStatus.CONFLICT)
                # Never publish through the mutable configured pathname, even after the check.
                try:
                    rename_new_directory(staging, workspace)
                except FileExistsError:
                    raise ImportFailure(HTTPStatus.CONFLICT) from None
                return ImportReceipt(workspace=name, inbox_moved=not self._root_is_selected())

    def _root_is_selected(self) -> bool:
        try:
            self._check_root(self.root.lstat())
        except (OSError, ImportFailure):
            return False
        return True

    def _check_root(self, info: os.stat_result) -> None:
        if (
            (info.st_dev, info.st_ino) != self.identity
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise ImportFailure(HTTPStatus.CONFLICT)
