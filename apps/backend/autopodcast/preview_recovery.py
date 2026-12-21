"""Offline review of one retained reply in a private inbox workspace."""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Literal

from autopodcast.episodes.episode import (
    EpisodeIdentity,
    _check_summary_task,
    _read_finished_transcript,
)
from autopodcast.episodes.summary_plan import supervised_plan
from autopodcast.preview_import import ImportFailure, ImportInbox
from autopodcast.storage.json_input import read_bounded
from autopodcast.summaries.direct import check_direct_reply
from autopodcast.summaries.map_reduce import check_map_reply, check_reduce_reply, publish_map_reply
from autopodcast.summaries.summary import QuoteMismatch, SummaryError, ValidatedSummary
from autopodcast.summaries.summary_tasks import _RESPONSE_LIMIT, _publish_validated

REPLY_LIMIT = _RESPONSE_LIMIT


@dataclass(frozen=True)
class Retained:
    path: Path
    identity: EpisodeIdentity
    source: Path
    stage: Literal["review_direct", "review_map", "review_reduce"]
    chunk: str | None
    version: str
    original: bytes
    filename: str

    def check(self, body: bytes) -> tuple[Path, ValidatedSummary]:
        args = self.identity.task_id, self.source, self.path
        if self.stage == "review_map" and self.chunk is not None:
            return check_map_reply(*args, self.chunk, body)
        if self.stage == "review_reduce":
            return check_reduce_reply(*args, body)
        if self.stage == "review_direct":
            return check_direct_reply(*args, body)
        raise ImportFailure(HTTPStatus.CONFLICT)


def _issue(exc: SummaryError) -> dict[str, object]:
    if isinstance(exc, QuoteMismatch):
        return {"issue": "quote_mismatch", "quote_index": exc.index}
    return {"issue": "rejected"}


class PreviewRecovery:
    def __init__(self, inbox: ImportInbox) -> None:
        self.inbox = inbox

    @contextmanager
    def _retained(self, name: str, *, shared: bool) -> Iterator[Retained]:
        with self.inbox.open_episode(name, shared=shared) as (path, identity):
            source, _ = _read_finished_transcript(path, identity)
            _check_summary_task(path, identity, source)
            plan = supervised_plan(identity.task_id, source, path, allow_direct=True)
            stage = plan["next"]
            retained_path = plan.get("path")
            if stage not in ("review_direct", "review_map", "review_reduce") or not retained_path:
                raise ImportFailure(HTTPStatus.CONFLICT)
            if plan.get("response_count") != 1:
                raise ImportFailure(HTTPStatus.CONFLICT)
            task = path / "summary-tasks" / identity.task_id
            original_path = Path(retained_path)
            if original_path.parent != task:
                raise ImportFailure(HTTPStatus.CONFLICT)
            original = read_bounded(original_path, REPLY_LIMIT)
            directory = path.stat()
            chunk = plan.get("chunk")
            context = (
                f"{directory.st_dev}:{directory.st_ino}:{identity.task_id}:"
                f"{stage}:{chunk}:{original_path.name}"
            )
            version = hashlib.sha256(context.encode() + b"\0" + original).hexdigest()
            provider = "Gateway" if original_path.name.startswith("gateway-") else "Codex"
            yield Retained(
                path, identity, source, stage, chunk, version, original, f"{provider}-response.json"
            )

    def inspect(self, name: str) -> dict[str, object]:
        with self._retained(name, shared=True) as saved:
            try:
                saved.check(saved.original)
            except SummaryError as exc:
                issue = _issue(exc)
            else:
                issue = {"issue": "valid"}
            return {
                "version": saved.version,
                "stage": saved.stage,
                "chunk": saved.chunk,
                "max_bytes": REPLY_LIMIT,
                **issue,
            }

    def download(self, name: str, version: str) -> tuple[bytes, str]:
        with self._retained(name, shared=True) as saved:
            if version != saved.version:
                raise ImportFailure(HTTPStatus.CONFLICT)
            return saved.original, saved.filename

    def restore(self, name: str, version: str, body: bytes) -> dict[str, object] | None:
        with self._retained(name, shared=False) as saved:
            if version != saved.version:
                raise ImportFailure(HTTPStatus.CONFLICT)
            try:
                task, validated = saved.check(body)
                if saved.stage == "review_map" and saved.chunk is not None:
                    publish_map_reply(task, saved.chunk, validated)
                else:
                    _publish_validated(task, validated)
            except SummaryError as exc:
                return _issue(exc)
            return None
