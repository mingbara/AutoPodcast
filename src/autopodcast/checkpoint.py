"""Private, single-writer local ASR window checkpoints; not a job scheduler."""

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
from pathlib import Path
from uuid import uuid4

from autopodcast.json_input import parse_json
from autopodcast.transcript import Transcript


class CheckpointError(ValueError):
    """Safe checkpoint failure without source or transcript payload."""


class Checkpoint:
    """SQLite transactions make each complete window reusable after process interruption."""

    def __init__(self, path: Path, audio_hash: str, backend_key: str) -> None:
        self.path = path
        self.lock_fd = -1
        self.connection: sqlite3.Connection | None = None
        self.next_index = 0
        try:
            if path.name != "checkpoint.sqlite3" or not path.parent.is_dir() or path.is_symlink():
                raise CheckpointError(
                    "Checkpoint must be named checkpoint.sqlite3 in a trusted directory"
                )
            if not os.path.lexists(path) and any(
                os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm")
            ):
                raise CheckpointError("New checkpoint cannot use an occupied SQLite sidecar")
            self.lock_fd = os.open(
                str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
            )
            if not stat.S_ISREG(os.fstat(self.lock_fd).st_mode):
                raise CheckpointError("Checkpoint lock must be a regular file")
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CheckpointError("Checkpoint is already in use") from None
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                metadata = os.fstat(fd)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    raise CheckpointError("Checkpoint must be a regular file without hardlinks")
                if stat.S_IMODE(metadata.st_mode) & 0o077:
                    raise CheckpointError(
                        "Checkpoint permissions must not allow group or other access"
                    )
            finally:
                os.close(fd)
            self.connection = sqlite3.connect(path, timeout=0)
            self.connection.execute("PRAGMA synchronous=FULL")
            self.connection.execute("CREATE TABLE IF NOT EXISTS identity (value TEXT NOT NULL)")
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS windows "
                "(idx INTEGER PRIMARY KEY, pcm_hash TEXT NOT NULL, transcript TEXT NOT NULL)"
            )
            identity = json.dumps(
                {
                    "version": 1,
                    "audio_sha256": audio_hash,
                    "backend": backend_key,
                    "pcm": "16000-mono-s16le-window-20000ms-v1",
                },
                sort_keys=True,
            )
            rows = self.connection.execute("SELECT value FROM identity LIMIT 2").fetchall()
            if not rows:
                if self.connection.execute("SELECT 1 FROM windows LIMIT 1").fetchone():
                    raise CheckpointError("Checkpoint identity is missing for existing windows")
                self.connection.execute("INSERT INTO identity VALUES (?)", (identity,))
                self.connection.commit()
            elif rows != [(identity,)]:
                raise CheckpointError("Checkpoint input, backend or settings do not match")
            self.transcript_id = "tr-" + uuid4().hex
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            if self.connection is not None:
                self.connection.close()
                self.connection = None
        finally:
            if self.lock_fd >= 0:
                os.close(self.lock_fd)
                self.lock_fd = -1

    def get(self, pcm: bytes) -> Transcript | None:
        assert self.connection is not None
        row = self.connection.execute(
            "SELECT pcm_hash, length(CAST(transcript AS BLOB)) FROM windows WHERE idx = ?",
            (self.next_index,),
        ).fetchone()
        if row is None:
            if self.connection.execute(
                "SELECT 1 FROM windows WHERE idx > ? LIMIT 1", (self.next_index,)
            ).fetchone():
                raise CheckpointError("Checkpoint has missing windows")
            return None
        if row[1] > 8 * 1024 * 1024:
            raise CheckpointError("Checkpoint window exceeds the size limit")
        if row[0] != hashlib.sha256(pcm).hexdigest():
            raise CheckpointError("Checkpoint window PCM does not match current decoding")
        try:
            data = self.connection.execute(
                "SELECT transcript FROM windows WHERE idx = ?", (self.next_index,)
            ).fetchone()
            assert data is not None
            part = parse_json(Transcript, data[0].encode("utf-8"))
        except (ValueError, UnicodeError, AttributeError):
            raise CheckpointError("Checkpoint window is invalid") from None
        self.next_index += 1
        return part

    def put(self, pcm: bytes, part: Transcript) -> None:
        assert self.connection is not None
        serialized = part.model_dump_json()
        if len(serialized.encode("utf-8")) > 8 * 1024 * 1024:
            raise CheckpointError("Checkpoint window exceeds the size limit")
        self.connection.execute(
            "INSERT INTO windows VALUES (?, ?, ?)",
            (self.next_index, hashlib.sha256(pcm).hexdigest(), serialized),
        )
        self.connection.commit()
        self.next_index += 1

    def finish(self) -> None:
        assert self.connection is not None
        if self.connection.execute(
            "SELECT 1 FROM windows WHERE idx >= ? LIMIT 1", (self.next_index,)
        ).fetchone():
            raise CheckpointError("Checkpoint has windows beyond decoded audio")
