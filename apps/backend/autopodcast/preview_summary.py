"""Operator-confirmed, single-request summary work in the localhost inbox."""

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from typing import Annotated, Literal

from pydantic import StringConstraints

from autopodcast.codex.codex_provider import (
    CodexCancelled,
    CodexError,
    DirectScope,
    ReduceScope,
    Runner,
    Settings,
    run_direct,
    run_map,
    run_reduce,
)
from autopodcast.codex.codex_usage import latest_usage
from autopodcast.episodes.episode import (
    EpisodeIdentity,
    _check_summary_task,
    _read_finished_transcript,
)
from autopodcast.episodes.episode_labels import load_episode_labels
from autopodcast.episodes.summary_plan import supervised_plan
from autopodcast.exports.obsidian import _render
from autopodcast.preview_import import ImportFailure, ImportInbox
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.map_reduce import ResumePlan, require_plan_field
from autopodcast.summaries.summary import Contract, SummaryError
from autopodcast.summaries.summary_tasks import load_export_source

_CONSENT_SECONDS = 300


class SummaryOptions(Contract):
    model: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    effort: Literal["low", "medium", "high", "xhigh"]


class SummaryConsent(Contract):
    approval: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]
    included_only: bool


class _PreviewOnly:
    def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
        raise AssertionError("Preparing a browser scope cannot call a provider")


@dataclass(frozen=True)
class _Approval:
    token: str
    workspace: str
    directory: tuple[int, int]
    task_id: str
    stage: Literal["map", "reduce", "direct"]
    chunk: str | None
    settings: Settings
    digests: tuple[bytes, bytes]
    expires: float


def _directory(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino


def _digests(request: bytes, schema: bytes) -> tuple[bytes, bytes]:
    return hashlib.sha256(request).digest(), hashlib.sha256(schema).digest()


def _plan(path: Path, identity: EpisodeIdentity) -> tuple[Path, ResumePlan]:
    source, _ = _read_finished_transcript(path, identity)
    _check_summary_task(path, identity, source)
    return source, supervised_plan(identity.task_id, source, path, allow_direct=True)


def _dispatch(
    path: Path,
    source: Path,
    identity: EpisodeIdentity,
    plan: ResumePlan,
    settings: Settings,
    runner: Runner,
    *,
    confirm: Callable[[int | DirectScope | ReduceScope], bool],
    inspect_request: Callable[[bytes, bytes], None],
) -> None:
    if plan["next"] == "map":
        run_map(
            identity.task_id,
            require_plan_field(plan, "chunk"),
            source,
            path,
            settings,
            runner,
            confirm=confirm,
            included_only=True,
            inspect_request=inspect_request,
        )
    elif plan["next"] == "direct":
        run_direct(
            identity.task_id,
            source,
            path,
            settings,
            runner,
            confirm=confirm,
            included_only=True,
            inspect_request=inspect_request,
        )
    elif plan["next"] == "reduce":
        run_reduce(
            identity.task_id,
            source,
            path,
            settings,
            runner,
            confirm=confirm,
            included_only=True,
            inspect_request=inspect_request,
        )
    else:
        raise ImportFailure(HTTPStatus.CONFLICT)


class PreviewSummaries:
    def __init__(
        self, inbox: ImportInbox, runner: Runner | None, *, usage_events: bool = False
    ) -> None:
        self.inbox = inbox
        self.runner = runner
        self._usage_events = usage_events
        self._lock = Lock()
        self._approval: _Approval | None = None
        self._active: str | None = None
        self._worker: Thread | None = None
        self._last: tuple[str, str] | None = None
        self._closed = False

    def status(self, name: str) -> dict[str, object]:
        with self._lock:
            active = self._active
            last = self._last
        if active == name:
            return {"next": "running", "enabled": self.runner is not None}
        with self.inbox.open_episode(name, shared=True) as (path, identity):
            _, plan = _plan(path, identity)
            try:
                usage = latest_usage(path / "summary-tasks" / identity.task_id)
            except (OSError, JSONInputError, SummaryError):
                usage = {"state": "unavailable"}
        return {
            "next": plan["next"],
            "chunk": plan.get("chunk"),
            "total_chunks": plan["total_chunks"],
            "validated_maps": plan.get("validated_maps"),
            "enabled": self.runner is not None,
            "attempt": last[1] if last is not None and last[0] == name else None,
            "usage": usage,
        }

    def prepare(self, name: str, model: str, effort: str) -> dict[str, object]:
        settings = Settings(model, effort, usage_events=self._usage_events)
        settings.validate()
        digests: tuple[bytes, bytes] | None = None
        size = 0
        scope: dict[str, int] = {}

        def describe(details: int | DirectScope | ReduceScope) -> bool:
            if isinstance(details, DirectScope):
                scope["raw_segments"] = details.segment_count
            elif isinstance(details, ReduceScope):
                scope.update(maps=details.map_count, raw_segments=details.evidence_count)
            return False

        def inspect(request: bytes, schema: bytes) -> None:
            nonlocal digests, size
            digests = _digests(request, schema)
            size = len(request) + len(schema)

        with self._lock:
            if self.runner is None or self._closed:
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
            if self._active is not None:
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._approval = None
            with self.inbox.open_episode(name, shared=False) as (path, identity):
                source, plan = _plan(path, identity)
                step = plan["next"]
                if step not in ("direct", "map", "reduce"):
                    raise ImportFailure(HTTPStatus.CONFLICT)
                try:
                    _dispatch(
                        path,
                        source,
                        identity,
                        plan,
                        settings,
                        _PreviewOnly(),
                        confirm=describe,
                        inspect_request=inspect,
                    )
                except CodexCancelled:
                    pass
                if digests is None:
                    raise ImportFailure(HTTPStatus.CONFLICT)
                self._approval = approval = _Approval(
                    secrets.token_urlsafe(24),
                    name,
                    _directory(path),
                    identity.task_id,
                    step,
                    plan.get("chunk"),
                    settings,
                    digests,
                    monotonic() + _CONSENT_SECONDS,
                )
        return {
            "approval": approval.token,
            "stage": step,
            "chunk": approval.chunk,
            "total_chunks": plan["total_chunks"],
            "bytes": size,
            "model": model,
            "effort": effort,
            "speed": "standard" if approval.settings.usage_events else "default",
            **scope,
        }

    def send(self, name: str, token: str, *, included_only: bool) -> None:
        with self._lock:
            if self.runner is None or self._closed:
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
            approval = self._approval
            if (
                included_only is not True
                or self._active is not None
                or approval is None
                or name != approval.workspace
                or not secrets.compare_digest(token, approval.token)
                or monotonic() >= approval.expires
            ):
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._approval = None
            self._active = name
            worker = Thread(target=self._send, args=(approval, self.runner), name="preview-summary")
            self._worker = worker
            try:
                worker.start()
            except RuntimeError:
                self._active, self._worker = None, None
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE) from None

    def _send(self, approval: _Approval, runner: Runner) -> None:
        def inspect(request: bytes, schema: bytes) -> None:
            if monotonic() >= approval.expires or _digests(request, schema) != approval.digests:
                raise CodexError("The exact approved request changed or expired")

        state = "stopped"
        try:
            with self.inbox.open_episode(approval.workspace, shared=False) as (path, identity):
                if _directory(path) != approval.directory or identity.task_id != approval.task_id:
                    raise ImportFailure(HTTPStatus.CONFLICT)
                source, plan = _plan(path, identity)
                if plan["next"] != approval.stage or plan.get("chunk") != approval.chunk:
                    raise ImportFailure(HTTPStatus.CONFLICT)
                _dispatch(
                    path,
                    source,
                    identity,
                    plan,
                    approval.settings,
                    runner,
                    confirm=lambda _: True,
                    inspect_request=inspect,
                )
                state = "validated"
        except Exception:
            # Never expose provider logs, credentials, paths or raw rejected output.
            pass
        finally:
            with self._lock:
                self._last = approval.workspace, state
                self._active = None

    def note(self, name: str) -> bytes:
        with self.inbox.open_episode(name, shared=True) as (path, identity):
            source, _ = _read_finished_transcript(path, identity)
            _check_summary_task(path, identity, source)
            transcript, validated = load_export_source(identity.task_id, source, path)
            labels = load_episode_labels(path, identity.task_id, transcript.episode_id)
            return _render(transcript, validated, labels) + b"\n\n"

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._approval = None
            worker = self._worker
        if worker is not None:
            worker.join()
