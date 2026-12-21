"""Bounded foreground execution for one already prepared episode."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from threading import Event

import httpx2

from autopodcast.episodes.episode import episode_summary_target
from autopodcast.episodes.gateway_summary import GatewayApproval, Target, run_locked
from autopodcast.episodes.summary_plan import supervised_plan
from autopodcast.providers.gateway import GatewayError, GatewaySettings
from autopodcast.providers.gateway_usage import Format, Stage
from autopodcast.summaries.map_reduce import _TOTAL_LIMIT, map_status
from autopodcast.summaries.summary import SummaryError
from autopodcast.summaries.summary_tasks import _json, _load_task, _read


@dataclass(frozen=True)
class EpisodeScope:
    task_id: str
    transcript_hash: str
    language: str
    manifest_hash: str
    endpoint: str
    model: str
    response_format: Format
    completed: tuple[tuple[str, str], ...]
    steps: tuple[tuple[Stage, str | None], ...]


def _digest(path: Path) -> str:
    return sha256(_read(path, _TOTAL_LIMIT)).hexdigest()


def episode_scope(target: Target, settings: GatewaySettings) -> EpisodeScope:
    plan = supervised_plan(*target, allow_direct=True)
    action = plan["next"]
    if action not in ("direct", "map", "reduce"):
        raise SummaryError(f"Episode dispatch blocked: {action}")
    task, manifest, _ = _load_task(*target)
    completed: list[tuple[str, str]] = []
    steps: list[tuple[Stage, str | None]] = []
    if action == "direct":
        steps.append(("direct", None))
    else:
        for row in map_status(*target):
            chunk = row["chunk_id"]
            if row["state"] == "validated":
                completed.append((chunk, _digest(task / "map-results" / f"{chunk}.json")))
            elif row["state"] == "pending":
                steps.append(("map", chunk))
            else:
                raise SummaryError("Map requires review")
        steps.append(("reduce", None))
    endpoint = str(settings.endpoint())
    if settings.api_key in settings.base_url or settings.api_key in endpoint:
        raise GatewayError("Invalid Gateway destination")
    return EpisodeScope(
        target[0],
        manifest.transcript_hash,
        manifest.language,
        sha256(_json(manifest.model_dump())).hexdigest(),
        endpoint,
        settings.model,
        settings.response_format,
        tuple(sorted(completed)),
        tuple(steps),
    )


def run_episode(
    workspace: Path,
    settings: GatewaySettings,
    transport: httpx2.BaseTransport,
    *,
    confirm_step: Callable[[GatewayApproval], bool] | None = None,
    confirm_episode: Callable[[EpisodeScope], bool] | None = None,
    stop: Event | None = None,
    confirm_simulation: Callable[[EpisodeScope], bool] | None = None,
    on_validated: Callable[[Stage, str | None], None] | None = None,
) -> None:
    if confirm_simulation is not None:
        if (
            type(transport) is not httpx2.MockTransport
            or settings.supervised
            or confirm_episode is not None
        ):
            raise GatewayError("Episode approval requires offline simulation")
        confirm_episode = confirm_simulation
    with episode_summary_target(workspace) as target:
        run_episode_locked(
            target,
            settings,
            transport,
            confirm_step=confirm_step,
            confirm_episode=confirm_episode,
            stop=stop,
            on_validated=on_validated,
        )


def run_episode_locked(
    target: Target,
    settings: GatewaySettings,
    transport: httpx2.BaseTransport,
    *,
    confirm_step: Callable[[GatewayApproval], bool] | None = None,
    confirm_episode: Callable[[EpisodeScope], bool] | None = None,
    stop: Event | None = None,
    on_validated: Callable[[Stage, str | None], None] | None = None,
) -> None:
    """The caller holds the episode lock for the complete run."""
    if (confirm_step is None) == (confirm_episode is None):
        raise GatewayError("Select exactly one confirmation mode")
    if confirm_episode is not None and type(transport) is not httpx2.MockTransport:
        settings.verify_route(transfer=True)
    scope = episode_scope(target, settings)
    if confirm_episode is not None and confirm_episode(scope) is not True:
        raise GatewayError("Episode cancelled before sending")
    expected = scope

    def approve(request: GatewayApproval) -> bool:
        if (request.stage, request.chunk) != expected.steps[0]:
            raise SummaryError("Episode step changed")
        if confirm_step is not None and confirm_step(request) is not True:
            return False
        if episode_scope(target, settings) != expected:
            raise SummaryError("Episode scope changed")
        return True

    for index, (stage, chunk) in enumerate(scope.steps):
        if stop is not None and stop.is_set():
            return
        if episode_scope(target, settings) != expected:
            raise SummaryError("Episode scope changed")
        path = run_locked(
            target,
            settings,
            transport,
            confirm=approve,
            expected_stage=stage,
            stop=stop,
        )
        if stage == "map" and chunk is not None:
            completed = (*expected.completed, (chunk, _digest(path)))
            expected = replace(
                expected, completed=tuple(sorted(completed)), steps=scope.steps[index + 1 :]
            )
        if on_validated is not None:
            on_validated(stage, chunk)
