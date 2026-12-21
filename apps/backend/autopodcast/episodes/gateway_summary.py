"""One supervised Gateway request under the existing episode workspace lock."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import monotonic_ns

import httpx2

from autopodcast.episodes.episode import episode_summary_target
from autopodcast.episodes.summary_plan import supervised_plan
from autopodcast.providers.base import SummaryRequest
from autopodcast.providers.gateway import (
    OPENAI_OUTPUT_LIMIT,
    GatewayError,
    GatewayProvider,
    GatewayResponse,
    GatewayScope,
    GatewaySettings,
    prepare_gateway_request,
)
from autopodcast.providers.gateway_usage import (
    MODEL_PATTERN,
    GatewayReceipt,
    Stage,
    openai_reserved,
)
from autopodcast.providers.requests import direct_request, map_request, reduce_request
from autopodcast.storage.artifacts import publish_new_file, replace_local_file
from autopodcast.summaries.direct import PROMPT_SELECTION, direct_import, prepare_direct_snapshot
from autopodcast.summaries.map_reduce import (
    MAP_PROMPT_SELECTION,
    REDUCE_PROMPT_SELECTION,
    map_import,
    prepare_map_snapshot,
    prepare_reduce_snapshot,
    reduce_import,
)
from autopodcast.summaries.summary import SelectionSummary, SummaryError
from autopodcast.summaries.summary_tasks import _json, _parse, _safe_dir

type Target = tuple[str, Path, Path]


@dataclass(frozen=True)
class GatewayApproval:
    task_id: str
    stage: Stage
    chunk: str | None
    scope: GatewayScope
    reserved: int | None = None
    previous: int = 0


def _snapshot(
    target: Target, stage: Stage, chunk: str | None
) -> tuple[SummaryRequest, dict[str, bytes]]:
    if stage == "direct":
        _, files = prepare_direct_snapshot(*target)
    elif stage == "reduce":
        _, files = prepare_reduce_snapshot(*target)
    else:
        if chunk is None:
            raise SummaryError("Missing map chunk")
        _, files = prepare_map_snapshot(*target, chunk, create=True)
    # Leave the issued offline package intact. Only the approved HTTP request uses selections.
    prompt = {
        "direct": PROMPT_SELECTION,
        "map": MAP_PROMPT_SELECTION,
        "reduce": REDUCE_PROMPT_SELECTION,
    }[stage]
    wire = {
        **files,
        "prompt.md": prompt,
        "summary.schema.json": _json(SelectionSummary.model_json_schema()),
    }
    if stage == "direct":
        request = direct_request(wire)
    elif stage == "reduce":
        request = reduce_request(wire, select_quotes=True)
    else:
        request = map_request(
            wire["manifest.json"],
            wire["transcript.jsonl"],
            wire["prompt.md"],
            wire["summary.schema.json"],
        )
    return request, files


def _finish(
    task: Path,
    receipt: GatewayReceipt,
    started: int,
    result: GatewayResponse | None,
    key: str,
) -> None:
    model = result.reported_model if result else None
    if not model or key in model or not re.fullmatch(MODEL_PATTERN, model):
        model = None
    finished = receipt.model_copy(
        update={
            "state": "response_received" if result else "delivery_unknown",
            "duration_ms": (monotonic_ns() - started) // 1_000_000,
            "reported_model": model,
            "tokens": result.tokens if result else None,
        }
    )
    directory = task / "gateway-usage"
    _safe_dir(directory)
    replace_local_file(directory / receipt.filename, finished.encoded())


def run_gateway_next(
    workspace: Path,
    settings: GatewaySettings,
    transport: httpx2.BaseTransport,
    *,
    confirm: Callable[[GatewayApproval], bool],
    expected_stage: Stage | None = None,
) -> Path:
    """Select and validate one step. The caller must verify billing and route eligibility."""
    with episode_summary_target(workspace) as target:
        return run_locked(
            target, settings, transport, confirm=confirm, expected_stage=expected_stage
        )


def run_locked(
    target: Target,
    settings: GatewaySettings,
    transport: httpx2.BaseTransport,
    *,
    confirm: Callable[[GatewayApproval], bool],
    expected_stage: Stage | None = None,
    stop: Event | None = None,
    openai_budget: int | None = None,
) -> Path:
    """Execute while the caller holds the exclusive episode lock."""
    plan = supervised_plan(*target, allow_direct=expected_stage != "map")
    stage = plan["next"]
    if stage not in ("direct", "map", "reduce"):
        raise SummaryError(f"Gateway dispatch blocked: {stage}")
    if expected_stage is not None and stage != expected_stage:
        raise SummaryError(f"Expected {expected_stage}, next stage is {stage}")
    chunk = plan.get("chunk")
    task = target[2] / "summary-tasks" / target[0]
    if settings.openai != (openai_budget is not None):
        raise GatewayError("OpenAI requires a separate task budget and individual approval")
    request, files = _snapshot(target, stage, chunk)
    receipt: GatewayReceipt | None = None
    started = 0

    def approve(scope: GatewayScope) -> bool:
        nonlocal receipt, started
        previous = 0
        reserved = None
        if openai_budget is not None:
            previous = openai_reserved(task)
            # Conservative local reservation, not a provider-side billing guarantee.
            reserved = scope.size_bytes + 4096 + OPENAI_OUTPUT_LIMIT
            if previous + reserved > openai_budget:
                raise GatewayError("OpenAI task token budget exceeded")
        if confirm(GatewayApproval(target[0], stage, chunk, scope, reserved, previous)) is not True:
            return False
        if (
            supervised_plan(*target, allow_direct=expected_stage != "map") != plan
            or _snapshot(target, stage, chunk)[1] != files
        ):
            raise SummaryError("Summary inputs changed during Gateway confirmation")
        if settings.openai and previous != openai_reserved(task):
            raise GatewayError("OpenAI task budget changed during confirmation")
        if settings.supervised:
            settings.verify_route(transfer=True)
        if stop is not None and stop.is_set():
            return False
        record = GatewayReceipt(
            task_id=target[0],
            stage=stage,
            chunk=chunk,
            requested_model=scope.model,
            response_format=scope.response_format,
            body_sha256=scope.body_sha256,
            openai_reserved_tokens=reserved,
        )
        directory = task / "gateway-usage"
        directory.mkdir(mode=0o700, exist_ok=True)
        _safe_dir(directory)
        publish_new_file(directory / record.filename, record.encoded())
        receipt = record
        started = monotonic_ns()
        return True

    provider = GatewayProvider(transport, confirm=approve)
    try:
        result = provider.execute(request.prompt, request.schema, settings)
    except GatewayError:
        if receipt is not None:
            _finish(task, receipt, started, None, settings.api_key)
        raise
    assert receipt is not None
    suffix = f"-{chunk}" if chunk else ""
    saved = task / f"gateway-{stage}-response{suffix}.json"
    publish_new_file(saved, result.response)
    _finish(task, receipt, started, result, settings.api_key)
    # Only offline recovery may import the old excerpt format.
    _parse(SelectionSummary, result.response)
    if stage == "direct":
        return direct_import(*target, saved, sent_files=files)
    if stage == "reduce":
        return reduce_import(*target, saved, sent_files=files)
    assert chunk is not None
    return map_import(*target, chunk, saved)


@dataclass(frozen=True)
class PreviewGateway:
    """Keep simulated requests isolated from the explicitly configured local service."""

    settings: GatewaySettings
    transport: httpx2.MockTransport | None

    @property
    def live(self) -> bool:
        return self.transport is None

    def __post_init__(self) -> None:
        endpoint = self.settings.endpoint()
        if self.transport is None:
            self.settings.verify_route(transfer=True)
        elif not isinstance(self.transport, httpx2.MockTransport) or self.settings.api_key in str(
            endpoint
        ):
            raise GatewayError("Invalid preview route")

    def preview(self, target: Target, stage: Stage, chunk: str | None) -> GatewayApproval:
        request, _ = _snapshot(target, stage, chunk)
        scope, _ = prepare_gateway_request(request.prompt, request.schema, self.settings)
        return GatewayApproval(target[0], stage, chunk, scope)

    def send(self, target: Target, confirm: Callable[[GatewayApproval], bool]) -> None:
        if self.transport is None:
            with self.settings.live_transport() as transport:
                run_locked(target, self.settings, transport, confirm=confirm)
        else:
            run_locked(target, self.settings, self.transport, confirm=confirm)
