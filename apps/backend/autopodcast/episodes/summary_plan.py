"""Read-only routing for the supervised workspace command."""

import os
from pathlib import Path

from autopodcast.codex.codex_usage import unresolved_attempt
from autopodcast.providers.gateway_usage import episode_estimate
from autopodcast.speech.transcript import Transcript
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.direct import direct_eligible
from autopodcast.summaries.map_reduce import ResumePlan, _resume_plan
from autopodcast.summaries.summary import SummaryError
from autopodcast.summaries.summary_tasks import _load_task


def supervised_plan(
    task_id: str, transcript_path: Path, data_dir: Path, *, allow_direct: bool
) -> ResumePlan:
    """Choose one eligible stage under the caller's workspace lock, without writing files."""
    task, manifest, transcript = _load_task(task_id, transcript_path, data_dir)
    plan = _resume_plan(task, manifest, transcript, require_regular=True)
    if plan["next"] not in ("map", "reduce"):
        return plan

    # A pending map/reduce step means every existing result for a manifest chunk
    # passed the offline planner's validation, under the same workspace lock.
    completed_maps = {
        chunk
        for chunk in manifest.chunk_ids
        if os.path.lexists(task / "map-results" / f"{chunk}.json")
    }
    try:
        unresolved = unresolved_attempt(task, completed_maps)
    except (OSError, JSONInputError, SummaryError):
        # Unreadable history cannot prove a request is safe to send again.
        unresolved = True
    if unresolved:
        plan["next"] = "review_attempt"
        plan.pop("chunk", None)
    elif (
        allow_direct
        and plan["next"] == "map"
        and not completed_maps
        and not any(os.path.lexists(task / name) for name in ("reduce", "reduce-tree"))
        and direct_eligible(task, manifest, transcript)
    ):
        plan["next"] = "direct"
        plan.pop("chunk", None)
    return plan


def estimate_plan(plan: ResumePlan, transcript: Transcript) -> dict[str, int | str] | None:
    if plan["next"] not in ("direct", "map", "reduce") or not transcript.segments:
        return None
    duration = max(s.end_ms for s in transcript.segments) - min(
        s.start_ms for s in transcript.segments
    )
    if duration <= 0:
        return None
    requests = 1 if plan["next"] == "direct" else plan["total_chunks"] + 1
    return episode_estimate(duration, requests)


def gateway_progress(workspace: Path) -> dict[str, object]:
    """Read the current task under its lock without preparing a request."""
    from autopodcast.episodes.episode import episode_summary_target
    from autopodcast.providers.gateway_usage import episode_usage
    from autopodcast.summaries.map_reduce import map_status

    with episode_summary_target(workspace) as target:
        plan = supervised_plan(*target, allow_direct=True)
        maps = map_status(*target)
        task = target[2] / "summary-tasks" / target[0]
        pending = [row["chunk_id"] for row in maps if row["state"] == "pending"]
        action = plan["next"]
        remaining = {"direct": 1, "map": len(pending) + 1, "reduce": 1, "export": 0}
        try:
            usage = episode_usage(task, {row["chunk_id"] for row in maps})
        except (OSError, JSONInputError):
            usage = None
        return {
            "next": action,
            "chunk": plan.get("chunk"),
            "validated_maps": sum(row["state"] == "validated" for row in maps),
            "total_chunks": len(maps),
            "full_episode_estimate": estimate_plan(plan, _load_task(*target)[2]),
            "remaining_requests": remaining.get(action),
            "gateway_usage": usage,
        }
