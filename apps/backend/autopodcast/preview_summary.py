"""Operator-confirmed, scoped summary work in the localhost inbox."""

import hashlib
import secrets
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Literal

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
from autopodcast.episodes.summary_plan import estimate_plan, supervised_plan
from autopodcast.exports.obsidian import _render
from autopodcast.preview_import import ImportFailure, ImportInbox
from autopodcast.providers.gateway_usage import ModelName, episode_usage, latest_gateway_usage
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.map_reduce import ResumePlan, require_plan_field
from autopodcast.summaries.summary import Contract, SummaryError
from autopodcast.summaries.summary_tasks import _load_task, load_export_source

if TYPE_CHECKING:
    from autopodcast.episodes.gateway_episode import EpisodeScope
    from autopodcast.episodes.gateway_summary import GatewayApproval, PreviewGateway

_CONSENT_SECONDS = 300


class SummaryOptions(Contract):
    model: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    effort: Literal["low", "medium", "high", "xhigh"]


class GatewayOptions(Contract):
    provider: Literal["gateway"]
    gateway_live: bool = False
    whole_episode: bool = False
    model: ModelName


class SummaryConsent(Contract):
    approval: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]
    included_only: bool


class GatewayConsent(Contract):
    approval: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]
    gateway_no_paid: bool
    gateway_live: bool = False
    whole_episode: bool = False


class StopEpisode(Contract):
    run_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]


@dataclass
class _Run:
    total: int
    run_id: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    stop: Event = field(default_factory=Event)
    completed: int = 0


@dataclass(frozen=True)
class _GatewayPermit:
    token: str
    workspace: str
    directory: tuple[int, int]
    request: "GatewayApproval"
    episode: "EpisodeScope | None"
    expires: float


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
        self,
        inbox: ImportInbox,
        runner: Runner | None,
        *,
        usage_events: bool = False,
        gateway: "PreviewGateway | None" = None,
    ) -> None:
        self.inbox = inbox
        self.runner = runner
        self._gateway = gateway
        self._usage_events = usage_events
        self._lock = Lock()
        self._approval: _Approval | _GatewayPermit | None = None
        self._active: str | None = None
        self._run: _Run | None = None
        self._worker: Thread | None = None
        self._last: tuple[str, str] | None = None
        self._closed = False

    def status(self, name: str) -> dict[str, object]:
        with self._lock:
            active = self._active
            if active == name and self._run is not None:
                run = self._run
                return {
                    "next": "running",
                    "enabled": self.runner is not None,
                    "episode_run": {
                        "run_id": run.run_id,
                        "total": run.total,
                        "completed": run.completed,
                        "stopping": run.stop.is_set(),
                    },
                }
            last = self._last
        if active == name:
            return {"next": "running", "enabled": self.runner is not None}
        with self.inbox.open_episode(name, shared=True) as (path, identity):
            source, plan = _plan(path, identity)
            task = path / "summary-tasks" / identity.task_id
            gateway_usage = latest_gateway_usage(task)
            totals = None
            estimate = None
            if self._gateway:
                estimate = estimate_plan(plan, _load_task(identity.task_id, source, path)[2])
            if gateway_usage:
                try:
                    _, manifest, _ = _load_task(identity.task_id, source, path)
                    counts = episode_usage(task, set(manifest.chunk_ids))
                    totals = {key: str(value) for key, value in counts.items() if value is not None}
                except (OSError, JSONInputError, SummaryError):
                    totals = {"state": "unavailable"}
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
            "gateway_usage": gateway_usage,
            "gateway_totals": totals,
            "gateway_estimate": estimate,
            "gateway_live": bool(self._gateway and self._gateway.live),
            "gateway_model": self._gateway.settings.model if self._gateway else None,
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

    def prepare_gateway(
        self, name: str, model: str, *, live: bool, whole_episode: bool = False
    ) -> dict[str, object]:
        with self._lock:
            gateway = self._gateway
            if gateway is None or self._closed:
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
            if self._active is not None or model != gateway.settings.model or live != gateway.live:
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._approval = None
            with self.inbox.open_episode(name, shared=False) as (path, identity):
                source, plan = _plan(path, identity)
                stage = plan["next"]
                if stage not in ("direct", "map", "reduce"):
                    raise ImportFailure(HTTPStatus.CONFLICT)
                request = gateway.preview(
                    (identity.task_id, source, path), stage, plan.get("chunk")
                )
                episode = None
                if whole_episode:
                    from autopodcast.episodes.gateway_episode import episode_scope

                    if stage != "map":
                        raise ImportFailure(HTTPStatus.CONFLICT)
                    episode = episode_scope((identity.task_id, source, path), gateway.settings)
                self._approval = permit = _GatewayPermit(
                    secrets.token_urlsafe(24),
                    name,
                    _directory(path),
                    request,
                    episode,
                    monotonic() + _CONSENT_SECONDS,
                )
        return {
            **(
                {
                    "episode": {
                        "chunks": [chunk for _, chunk in episode.steps if chunk],
                        "language": episode.language,
                        "transcript_hash": episode.transcript_hash,
                    }
                }
                if episode
                else {}
            ),
            "provider": "gateway",
            "gateway_live": gateway.live,
            "approval": permit.token,
            "stage": stage,
            "chunk": request.chunk,
            "model": request.scope.model,
            "bytes": request.scope.size_bytes,
            "endpoint": request.scope.endpoint,
            "response_format": request.scope.response_format,
            "task_id": request.task_id,
            "body_sha256": request.scope.body_sha256,
        }

    def stop_episode(self, name: str, run_id: str) -> None:
        with self._lock:
            if self._active != name or self._run is None or self._run.run_id != run_id:
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._run.stop.set()

    def send(
        self,
        name: str,
        token: str,
        *,
        included_only: bool,
        gateway_live: bool | None = None,
        whole_episode: bool = False,
    ) -> None:
        with self._lock:
            gateway = gateway_live is not None
            if self._closed or (self._gateway is None if gateway else self.runner is None):
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
            approval = self._approval
            if (
                included_only is not True
                or self._active is not None
                or approval is None
                or (gateway and self._gateway is not None and self._gateway.live != gateway_live)
                or gateway != isinstance(approval, _GatewayPermit)
                or whole_episode
                != (isinstance(approval, _GatewayPermit) and approval.episode is not None)
                or name != approval.workspace
                or not secrets.compare_digest(token, approval.token)
                or monotonic() >= approval.expires
            ):
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._approval = None
            self._active = name
            run = (
                _Run(len(approval.episode.steps))
                if isinstance(approval, _GatewayPermit) and approval.episode
                else None
            )
            self._run = run
            worker = Thread(target=self._send, args=(approval, run), name="preview-summary")
            self._worker = worker
            try:
                worker.start()
            except RuntimeError:
                self._active, self._worker, self._run = None, None, None
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE) from None

    def _send(self, approval: _Approval | _GatewayPermit, run: _Run | None) -> None:
        def inspect(request: bytes, schema: bytes) -> None:
            if (
                not isinstance(approval, _Approval)
                or monotonic() >= approval.expires
                or _digests(request, schema) != approval.digests
            ):
                raise CodexError("The exact approved request changed or expired")

        state = "stopped"
        try:
            with self.inbox.open_episode(approval.workspace, shared=False) as (path, identity):
                if _directory(path) != approval.directory:
                    raise ImportFailure(HTTPStatus.CONFLICT)
                if isinstance(approval, _GatewayPermit):
                    if self._gateway is None:
                        raise ImportFailure(HTTPStatus.CONFLICT)
                    source, _ = _plan(path, identity)
                    if run is not None:
                        from autopodcast.episodes.gateway_episode import run_episode_locked

                        gateway = self._gateway
                        target = (identity.task_id, source, path)

                        def validated(stage: str, chunk: str | None) -> None:
                            with self._lock:
                                run.completed += 1

                        def accept(scope: "EpisodeScope") -> bool:
                            return (
                                scope == approval.episode
                                and gateway.preview(
                                    target, approval.request.stage, approval.request.chunk
                                )
                                == approval.request
                                and monotonic() < approval.expires
                            )

                        with (
                            gateway.settings.live_transport()
                            if gateway.transport is None
                            else nullcontext(gateway.transport)
                        ) as transport:
                            run_episode_locked(
                                target,
                                gateway.settings,
                                transport,
                                confirm_episode=accept,
                                stop=run.stop,
                                on_validated=validated,
                            )
                        if run.completed == run.total:
                            state = "validated"
                        return
                    self._gateway.send(
                        (identity.task_id, source, path),
                        lambda actual: (
                            monotonic() < approval.expires and actual == approval.request
                        ),
                    )
                    state = "validated"
                    return
                if self.runner is None or identity.task_id != approval.task_id:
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
                    self.runner,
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
                self._run = None

    def note(self, name: str) -> bytes:
        with self.inbox.open_episode(name, shared=True) as (path, identity):
            source, _ = _read_finished_transcript(path, identity)
            _check_summary_task(path, identity, source)
            transcript, validated = load_export_source(identity.task_id, source, path)
            labels = load_episode_labels(path, identity.task_id, transcript.episode_id)
            return _render(transcript, validated, labels) + b"\n\n"

    def request_close(self) -> None:
        with self._lock:
            self._closed = True
            self._approval = None
            if self._run is not None:
                self._run.stop.set()

    def close(self) -> None:
        self.request_close()
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join()
