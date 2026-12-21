"""Private single-writer ASR checkpoints with atomic per-window publication.

No SQLite files or sidecars are opened. Old SQLite checkpoints are not migrated:
they cannot provide trustworthy hashes for previously saved results.
"""

import fcntl
import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, StringConstraints

from autopodcast.speech.transcript import Transcript
from autopodcast.storage.json_input import JSONInputError, parse_json


class CheckpointError(ValueError):
    """Safe checkpoint failure without source or transcript payload."""


Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_MAX_RESULT_BYTES = 8 * 1024 * 1024
_MAX_RECORD_BYTES = 12 * 1024 * 1024
_WINDOW_NAME = re.compile(r"^(\d{8})\.json$")


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1]
    index: int
    pcm_hash: Hash
    result_hash: Hash
    transcript: str


class Identity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[3]
    audio_sha256: Hash
    backend: str
    pcm: Literal["16000-mono-s16le-window-20000ms-v1"]


_TEMP_PREFIX = ".autopodcast-checkpoint-"


def _read(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise CheckpointError("Checkpoint files must be private regular files")
        if info.st_nlink != 1:
            # A kill after link but before temp cleanup leaves precisely one
            # same-directory temporary alias. Do not delete it or follow symlinks.
            aliases = 0
            for sibling in path.parent.iterdir():
                if sibling.name.startswith(_TEMP_PREFIX):
                    meta = sibling.lstat()
                    if stat.S_ISREG(meta.st_mode) and (meta.st_dev, meta.st_ino) == (
                        info.st_dev,
                        info.st_ino,
                    ):
                        aliases += 1
            if info.st_nlink != 2 or aliases != 1:
                raise CheckpointError("Checkpoint file has unexpected hardlinks")
        if info.st_size > limit:
            raise CheckpointError("Checkpoint file exceeds the size limit")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise CheckpointError("Checkpoint file exceeds the size limit")
        return data


def _publish(path: Path, data: bytes) -> None:
    # Never replace a competing entry. A killed writer may leave a private
    # temporary alias, recognized by _read on the next run.
    with tempfile.NamedTemporaryFile(prefix=_TEMP_PREFIX, dir=path.parent) as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
        os.link(file.name, path)


def _load_identity(path: Path) -> Identity:
    try:
        return parse_json(Identity, _read(path, 8192))
    except JSONInputError:
        raise CheckpointError(
            "Unsupported or invalid checkpoint identity; start a new checkpoint"
        ) from None


def _check_lock(fd: int) -> None:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CheckpointError("Checkpoint lock must be a regular file without hardlinks")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise CheckpointError("Checkpoint lock must be private")


def _window_indices(directory: Path) -> set[int]:
    if directory.is_symlink() or not directory.is_dir():
        raise CheckpointError("Checkpoint windows must be a real directory")
    if stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise CheckpointError("Checkpoint windows directory must be private")
    return {
        int(match[1])
        for entry in directory.iterdir()
        if (match := _WINDOW_NAME.fullmatch(entry.name))
    }


def _load_window(path: Path, index: int, *, pcm_hash: str | None = None) -> Transcript:
    try:
        record = parse_json(Window, _read(path, _MAX_RECORD_BYTES))
        if record.index != index or (pcm_hash is not None and record.pcm_hash != pcm_hash):
            raise CheckpointError("Checkpoint window PCM or index does not match current decoding")
        raw = record.transcript.encode("utf-8")
        if len(raw) > _MAX_RESULT_BYTES:
            raise CheckpointError("Checkpoint window exceeds the size limit")
        if hashlib.sha256(raw).hexdigest() != record.result_hash:
            raise CheckpointError("Checkpoint window result hash mismatch")
        return parse_json(Transcript, raw)
    except CheckpointError:
        raise
    except (ValueError, UnicodeError):
        raise CheckpointError("Checkpoint window is invalid") from None


class CheckpointStatus(TypedDict):
    version: Literal[3]
    saved_windows: int
    stored_results_verified: Literal[True]
    source_pcm_verified: Literal[False]


def check_absent_checkpoint(path: Path) -> None:
    """Under the workspace lock, refuse saved windows without checkpoint identity."""
    directory = path.parent / "checkpoint-windows"
    try:
        directory.lstat()
    except FileNotFoundError:
        return
    if _window_indices(directory):
        raise CheckpointError("Checkpoint identity is missing for existing windows")


def checkpoint_status(path: Path, *, expected_audio_sha256: str | None = None) -> CheckpointStatus:
    """Verify a stopped checkpoint without opening its audio or initializing ASR."""
    if path.name != "checkpoint.json":
        raise CheckpointError("Checkpoint must be named checkpoint.json")
    fd = os.open(str(path) + ".lock", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        _check_lock(fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CheckpointError("Checkpoint is already in use") from None
        identity = _load_identity(path)
        if expected_audio_sha256 is not None and identity.audio_sha256 != expected_audio_sha256:
            raise CheckpointError("Checkpoint audio hash does not match the episode")
        directory = path.parent / "checkpoint-windows"
        indices = _window_indices(directory)
        if indices and max(indices) != len(indices) - 1:
            raise CheckpointError("Checkpoint has missing windows")
        for index in range(len(indices)):
            _load_window(directory / f"{index:08d}.json", index)
        return {
            "version": identity.version,
            "saved_windows": len(indices),
            "stored_results_verified": True,
            "source_pcm_verified": False,
        }
    finally:
        os.close(fd)


class Checkpoint:
    """One immutable result per window. An absent window is never a completed window."""

    def __init__(self, path: Path, audio_hash: str, backend_key: str) -> None:
        self.path = path
        self.lock_fd = -1
        self.next_index = 0
        self.windows = path.parent / "checkpoint-windows"
        try:
            if path.name != "checkpoint.json" or not path.parent.is_dir() or path.is_symlink():
                raise CheckpointError(
                    "Checkpoint must be named checkpoint.json in a trusted directory"
                )
            self.lock_fd = os.open(
                str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
            )
            _check_lock(self.lock_fd)
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CheckpointError("Checkpoint is already in use") from None
            identity = Identity(
                version=3,
                audio_sha256=audio_hash,
                backend=backend_key,
                pcm="16000-mono-s16le-window-20000ms-v1",
            )
            try:
                self.windows.mkdir(mode=0o700)
            except FileExistsError:
                pass
            self.indices = _window_indices(self.windows)
            if not os.path.lexists(path):
                if self.indices:
                    raise CheckpointError("Checkpoint identity is missing for existing windows")
                _publish(path, identity.model_dump_json().encode("utf-8"))
            if _load_identity(path) != identity:
                raise CheckpointError("Checkpoint input, backend or settings do not match")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self.lock_fd >= 0:
            os.close(self.lock_fd)
            self.lock_fd = -1

    def get(self, pcm: bytes) -> Transcript | None:
        if self.next_index not in self.indices:
            if any(index > self.next_index for index in self.indices):
                raise CheckpointError("Checkpoint has missing windows")
            return None
        path = self.windows / f"{self.next_index:08d}.json"
        part = _load_window(path, self.next_index, pcm_hash=hashlib.sha256(pcm).hexdigest())
        self.next_index += 1
        return part

    def put(self, pcm: bytes, part: Transcript) -> None:
        serialized = part.model_dump_json()
        raw = serialized.encode("utf-8")
        if len(raw) > _MAX_RESULT_BYTES:
            raise CheckpointError("Checkpoint window exceeds the size limit")
        record = Window(
            schema_version=1,
            index=self.next_index,
            pcm_hash=hashlib.sha256(pcm).hexdigest(),
            result_hash=hashlib.sha256(raw).hexdigest(),
            transcript=serialized,
        )
        payload = record.model_dump_json().encode("utf-8")
        if len(payload) > _MAX_RECORD_BYTES:
            raise CheckpointError("Checkpoint window exceeds the size limit")
        _publish(self.windows / f"{self.next_index:08d}.json", payload)
        self.indices.add(self.next_index)
        self.next_index += 1

    def finish(self) -> None:
        if any(index >= self.next_index for index in self.indices):
            raise CheckpointError("Checkpoint has windows beyond decoded audio")
