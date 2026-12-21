"""One explicitly started local transcription at a time for the preview inbox."""

import os
from dataclasses import dataclass, field
from http import HTTPStatus
from threading import Event, Lock, Thread
from typing import Literal

from autopodcast.episodes.episode import (
    BackendFactory,
    EpisodeError,
    _advance_locked,
    _read_finished_transcript,
    _WorkspaceBusy,
)
from autopodcast.episodes.episode_labels import load_episode_labels
from autopodcast.preview_import import ImportFailure, ImportInbox
from autopodcast.speech.captions import render_srt, render_vtt
from autopodcast.speech.transcript import Transcript
from autopodcast.storage.json_input import (
    TRANSCRIPT_JSON_LIMIT,
    JSONInputError,
    parse_json,
    read_bounded,
)
from autopodcast.summaries.summary import SummaryError


class _Paused(Exception):
    pass


@dataclass
class _Job:
    name: str
    title: str | None
    directory: tuple[int, int]
    task_id: str
    stop: Event = field(default_factory=Event)

    def check_stop(self) -> None:
        if self.stop.is_set():
            raise _Paused


class PreviewJobs:
    def __init__(self, inbox: ImportInbox, backend: BackendFactory | None) -> None:
        self.inbox = inbox
        self.backend = backend
        self._lock = Lock()
        self._job: _Job | None = None
        self._thread: Thread | None = None
        self._last: tuple[str, str] | None = None
        self._closing = False

    def start(self, name: str) -> None:
        if self.backend is None:
            raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
        with self._lock:
            if self._closing:
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
            if self._job is not None:
                raise ImportFailure(HTTPStatus.CONFLICT)
            with self.inbox.open_episode(name, shared=True) as (path, identity):
                labels = load_episode_labels(
                    path, identity.task_id, f"sha256:{identity.audio_sha256}"
                )
                info = path.stat()
                job = _Job(name, labels.title, (info.st_dev, info.st_ino), identity.task_id)
            worker = Thread(target=self._run, args=(job, self.backend), name="preview-asr")
            self._job, self._thread = job, worker
            try:
                worker.start()
            except RuntimeError:
                self._job, self._thread = None, None
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE) from None

    def _run(self, job: _Job, backend: BackendFactory) -> None:
        state = "failed"
        try:
            job.check_stop()
            with self.inbox.open_episode(job.name, shared=False) as (path, identity):
                info = path.stat()
                if (info.st_dev, info.st_ino) != job.directory or identity.task_id != job.task_id:
                    raise EpisodeError("Selected import was replaced")
                job.check_stop()
                _advance_locked(path, identity, backend, check_stop=job.check_stop)
            state = "ready"
        except _Paused:
            state = "paused"
        except _WorkspaceBusy:
            # Only the catalog's current lock check can assert that the workspace is busy.
            state = "failed"
        except Exception:
            # Native failures and local paths must not reach browser responses or logs.
            state = "failed"
        finally:
            with self._lock:
                self._last = job.name, state
                self._job = None

    def pause(self, name: str) -> None:
        with self._lock:
            if self._job is None or self._job.name != name:
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._job.stop.set()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            if self._job is not None:
                self._job.stop.set()
            worker = self._thread
        if worker is not None:
            worker.join()

    def catalog(self, selected: str | None = None) -> dict[str, object]:
        with self._lock:
            active = (
                None
                if self._job is None
                else (
                    self._job.name,
                    "stopping" if self._job.stop.is_set() else "running",
                    self._job.title,
                )
            )
            last = self._last
        names, truncated = self.inbox.names()
        for name in (selected, active[0] if active is not None else None):
            if name is not None and name not in names:
                names.insert(0, name)
        items: list[dict[str, object]] = []
        for name in names:
            row: dict[str, object] = {"workspace": name, "title": None, "downloads": []}
            try:
                with self.inbox.open_episode(name, shared=True) as (path, identity):
                    labels = load_episode_labels(
                        path, identity.task_id, f"sha256:{identity.audio_sha256}"
                    )
                    row["title"] = labels.title
                    if os.path.lexists(path / "transcription"):
                        try:
                            _read_finished_transcript(path, identity)
                        except (EpisodeError, JSONInputError, OSError):
                            row["state"] = "damaged"
                        else:
                            row["downloads"] = ["json"]
                            task = path / "summary-tasks" / identity.task_id / "manifest.json"
                            row["state"] = "ready" if task.is_file() else "incomplete"
                    else:
                        row["state"] = (
                            "paused" if os.path.lexists(path / "checkpoint.json") else "pending"
                        )
            except _WorkspaceBusy:
                row["state"] = "busy"
            except (EpisodeError, ImportFailure, JSONInputError, SummaryError, OSError):
                row["state"] = "unavailable"
            if active is not None and active[0] == name:
                row["state"] = active[1]
                row["title"] = active[2]
            elif (
                last is not None
                and last[0] == name
                and last[1] in ("failed", "paused")
                and row["state"] in ("pending", "paused")
            ):
                row["state"] = last[1]
            items.append(row)
        return {
            "items": items,
            "truncated": truncated,
            "can_transcribe": self.backend is not None,
            "active": active is not None,
        }

    def artifact(self, name: str, kind: Literal["json", "srt", "vtt"]) -> bytes:
        with self.inbox.open_episode(name, shared=True) as (path, identity):
            source, _ = _read_finished_transcript(path, identity)
            raw = read_bounded(source, TRANSCRIPT_JSON_LIMIT)
            if kind == "json":
                return raw
            stored = read_bounded(path / f"transcript.{kind}", TRANSCRIPT_JSON_LIMIT)
            transcript = parse_json(Transcript, raw)
            render = render_srt if kind == "srt" else render_vtt
            try:
                matches = render(transcript).encode() == stored
            except (ValueError, UnicodeError):
                matches = False
            if not matches:
                raise ImportFailure(HTTPStatus.CONFLICT)
            return stored
