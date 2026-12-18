"""Local summary exchange and an explicitly supervised Codex command."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.codex.codex_provider import (
    CodexCancelled,
    CodexError,
    DirectScope,
    LocalCodex,
    ReduceScope,
    Settings,
    run_direct,
    run_map,
    run_reduce,
)
from autopodcast.codex.codex_usage import UsageAttempt, estimate, usage_page
from autopodcast.episodes.episode import EpisodeError, episode_summary_target
from autopodcast.episodes.summary_plan import supervised_plan
from autopodcast.exports.obsidian import check_export_root, export_note
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.direct import direct_import, direct_prepare
from autopodcast.summaries.map_reduce import (
    map_import,
    map_prepare,
    map_repair,
    map_status,
    reduce_import,
    reduce_prepare,
    reduce_repair,
    require_plan_field,
    resume_plan,
)
from autopodcast.summaries.reduce_tree import tree_import, tree_prepare
from autopodcast.summaries.summary import SummaryError
from autopodcast.summaries.summary_tasks import (
    _load_task,
    import_revision,
    import_summary,
    list_revisions,
    prepare,
    prepare_revision,
)

app = typer.Typer(no_args_is_help=True, help="Prepare, validate and run summary tasks.")
Store = Annotated[Path, typer.Option(help="Trusted private local task storage.")]
TaskTarget = Annotated[str, typer.Argument(help="Task ID, or a path with --workspace.")]
TargetTranscript = Annotated[
    Path | None, typer.Option(help="Unchanged original transcript JSON for task-ID mode.")
]
TargetStore = Annotated[
    Path | None, typer.Option(help="Private task storage for task-ID mode (default: ./data).")
]
UseWorkspace = Annotated[bool, typer.Option(help="Interpret the first argument as a workspace.")]
IncludedOnly = Annotated[
    bool, typer.Option(help="Confirm credits are zero and auto-reload is off.")
]
# Keep the existing wire invocation until the separately consented JSONL live gate passes.
_CODEX_USAGE_EVENTS = False
# The synthetic direct-summary live gate passed; this switch allows a local rollback.
_CODEX_DIRECT_ENABLED = True


@contextmanager
def _summary_target(
    target: str, transcript: Path | None, data_dir: Path | None, workspace: bool
) -> Iterator[tuple[str, Path, Path]]:
    if workspace:
        if transcript is not None or data_dir is not None:
            raise SummaryError("Do not combine --workspace with --transcript or --data-dir")
        with episode_summary_target(Path(target)) as selection:
            yield selection
    else:
        if transcript is None:
            raise SummaryError("Provide --transcript for task-ID mode, or use --workspace")
        yield target, transcript, Path("data") if data_dir is None else data_dir


@app.command("prepare")
def prepare_command(
    transcript: Path, data_dir: Store = Path("data"), language: str = "zh-TW"
) -> None:
    """Create a private task package from transcript JSON. Does not upload it."""
    try:
        package = prepare(transcript, data_dir, language)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps(
            {
                "task_id": package.task_id,
                "package": str(package.path),
                "size_bytes": package.size_bytes,
                "notice": "Local only. Sharing this package discloses transcript text.",
            }
        )
    )


@app.command("import")
def import_command(
    task_id: str,
    response: Path,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    data_dir: Store = Path("data"),
) -> None:
    """Validate a complete response against the retained local task and original transcript."""
    try:
        path = import_summary(task_id, response, transcript, data_dir)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"task_id": task_id, "validated": str(path)}))


@app.command("direct-prepare")
def direct_prepare_command(
    task_id: TaskTarget,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Prepare an offline final-summary package from exactly one chunk."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as target:
            package = direct_prepare(*target)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps(
            {
                "task_id": package.task_id,
                "package": str(package.path),
                "size_bytes": package.size_bytes,
                "notice": "Contains transcript text; not uploaded.",
            }
        )
    )


@app.command("direct-import")
def direct_import_command(
    task_id: TaskTarget,
    response: Path,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    export_dir: Annotated[
        Path | None, typer.Option(help="Also export to an existing private directory.")
    ] = None,
    workspace: UseWorkspace = False,
) -> None:
    """Validate a single-chunk final response offline and optionally export the note."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as target:
            if export_dir is not None:
                export_dir = check_export_root(export_dir)
            path = direct_import(*target, response)
            _finish_summary_import(*target, path, export_dir)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)


@app.command("revision-list")
def revision_list_command(
    task_id: str,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    data_dir: Store = Path("data"),
    limit: Annotated[
        int, typer.Option(min=1, max=32, help="Number of revisions to revalidate.")
    ] = 10,
    after: Annotated[
        str | None, typer.Option(help="The previous page's next_after cursor.")
    ] = None,
) -> None:
    """List and revalidate saved revisions offline, in revision ID order."""
    try:
        page = list_revisions(task_id, transcript, data_dir, limit=limit, after=after)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps(page))


@app.command("revision-prepare")
def revision_prepare_command(
    task_id: str,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    output: Annotated[
        Path, typer.Option(help="New editable JSON file in a trusted private directory.")
    ],
    from_revision: Annotated[
        str | None, typer.Option(help="Start from a saved revision ID.")
    ] = None,
    data_dir: Store = Path("data"),
) -> None:
    """Copy a validated summary into a private editable draft; never upload it."""
    try:
        prepare_revision(task_id, transcript, data_dir, output, revision=from_revision)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps({"draft": str(output), "notice": "Local only. May contain private text."})
    )


@app.command("revision-import")
def revision_import_command(
    task_id: str,
    response: Path,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    data_dir: Store = Path("data"),
) -> None:
    """Validate and retain a local revision without replacing the original summary."""
    try:
        revision, path, reused = import_revision(task_id, response, transcript, data_dir)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"revision": revision, "validated": str(path), "reused": reused}))


@app.command("resume")
def resume_command(
    task_id: str,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    data_dir: Store = Path("data"),
    prepare_next: Annotated[
        bool, typer.Option(help="Prepare the next eligible map or reduce package locally.")
    ] = False,
    export_dir: Annotated[
        Path | None, typer.Option(help="Export an already validated summary to this directory.")
    ] = None,
) -> None:
    """Find the next summary step and optionally prepare or export it; never upload."""
    try:
        plan = resume_plan(task_id, transcript, data_dir)
        next_step = plan["next"]
        result: dict[str, object] = dict(plan)
        if next_step == "export" and export_dir is not None:
            note, reused = export_note(task_id, transcript, data_dir, export_dir)
            result.update(note=str(note), reused_note=reused)
        elif next_step == "map" and prepare_next:
            result["package"] = str(
                map_prepare(task_id, transcript, data_dir, require_plan_field(plan, "chunk"))
            )
        elif next_step == "reduce" and prepare_next:
            result["package"] = str(reduce_prepare(task_id, transcript, data_dir))
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps(result))


@app.command("map-status")
def map_status_command(
    task_id: str, transcript: Annotated[Path, typer.Option()], data_dir: Store = Path("data")
) -> None:
    """Check local map progress without starting a provider or changing any files."""
    try:
        chunks = map_status(task_id, transcript, data_dir)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps(
            {
                "task_id": task_id,
                "validated_count": sum(chunk["state"] == "validated" for chunk in chunks),
                "total_chunks": len(chunks),
                "chunks": chunks,
            }
        )
    )


@app.command("map-prepare")
def map_prepare_command(
    task_id: str,
    chunk: str,
    transcript: Annotated[Path, typer.Option()],
    data_dir: Store = Path("data"),
) -> None:
    """Prepare one local map package for a transcript chunk."""
    try:
        path = map_prepare(task_id, transcript, data_dir, chunk)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps({"package": str(path), "notice": "Contains transcript text; not uploaded."})
    )


@app.command("map-import")
def map_import_command(
    task_id: TaskTarget,
    chunk: str,
    response: Path,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Validate and retain one map response without overwriting it."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as (task, original, store):
            path = map_import(task, original, store, chunk, response)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"validated": str(path)}))


@app.command("map-repair")
def map_repair_command(
    task_id: TaskTarget,
    chunk: str,
    response: Path,
    output: Annotated[Path, typer.Option(help="New response copy in a trusted private directory.")],
    drop_unmatched: Annotated[
        bool, typer.Option(help="Omit optional quotes with no unique original match.")
    ] = False,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Repair quote citations offline, writing a copy for review and separate import."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as (task, original, store):
            reassigned, dropped = map_repair(
                task, original, store, chunk, response, output, drop_unmatched=drop_unmatched
            )
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps(
            {
                "response": str(output),
                "reassigned_quotes": reassigned,
                "dropped_quotes": dropped,
                "notice": "Not imported. Review the copy before running map-import.",
            }
        )
    )


@app.command("reduce-prepare")
def reduce_prepare_command(
    task_id: str, transcript: Annotated[Path, typer.Option()], data_dir: Store = Path("data")
) -> None:
    """Prepare a reduce package once every map response is validated."""
    try:
        path = reduce_prepare(task_id, transcript, data_dir)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps({"package": str(path), "notice": "Contains transcript text; not uploaded."})
    )


@app.command("reduce-repair")
def reduce_repair_command(
    task_id: TaskTarget,
    response: Path,
    output: Annotated[Path, typer.Option(help="New response copy in a trusted private directory.")],
    drop_unmatched: Annotated[
        bool, typer.Option(help="Omit optional quotes with no unique match in the reduce evidence.")
    ] = False,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Repair reduce quote citations offline for review and separate import."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as (task, original, store):
            reassigned, dropped = reduce_repair(
                task, original, store, response, output, drop_unmatched=drop_unmatched
            )
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps(
            {
                "response": str(output),
                "reassigned_quotes": reassigned,
                "dropped_quotes": dropped,
                "notice": "Not imported. Review the copy before running reduce-import.",
            }
        )
    )


@app.command("reduce-import")
def reduce_import_command(
    task_id: TaskTarget,
    response: Path,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    export_dir: Annotated[
        Path | None, typer.Option(help="Also export to an existing private directory.")
    ] = None,
    workspace: UseWorkspace = False,
) -> None:
    """Validate a reduce response offline and optionally export the note."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as (task, original, store):
            if export_dir is not None:
                export_dir = check_export_root(export_dir)
            path = reduce_import(task, original, store, response)
            _finish_summary_import(task, original, store, path, export_dir)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)


@app.command("usage")
def usage_command(
    task_id: TaskTarget,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
    limit: Annotated[int, typer.Option(min=1, max=64, help="Receipts per page.")] = 20,
    after: Annotated[str | None, typer.Option(help="Previous page's next_after cursor.")] = None,
) -> None:
    """Read recorded Codex requests and token estimates without calling a provider."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as target:
            task, _, _ = _load_task(*target)
            page = usage_page(task, limit=limit, after=after)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"task_id": task.name, **page}))


@app.command("reduce-tree-prepare")
def reduce_tree_prepare_command(
    task_id: TaskTarget,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Prepare or recover one bounded hierarchical reduce package, offline."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as target:
            pending = tree_prepare(*target)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(
        json.dumps(
            {
                "node": pending.node.id,
                "package": str(pending.path),
                "chunk_ids": pending.node.chunks,
                "notice": "Contains transcript text; not uploaded.",
            }
        )
    )


@app.command("reduce-tree-import")
def reduce_tree_import_command(
    task_id: TaskTarget,
    node: str,
    response: Path,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Validate one hierarchical reduce reply against its children, offline."""
    try:
        with _summary_target(task_id, transcript, data_dir, workspace) as target:
            saved, complete = tree_import(*target, node, response)
    except (OSError, SummaryError, EpisodeError, JSONInputError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"validated": str(saved), "complete": complete, "node": node}))


def _finish_summary_import(
    task_id: str, transcript: Path, data_dir: Path, saved: Path, export_dir: Path | None
) -> None:
    receipt: dict[str, str | bool] = {"validated": str(saved)}
    if export_dir is not None:
        try:
            note, reused = export_note(task_id, transcript, data_dir, export_dir)
        except (OSError, SummaryError):
            typer.echo(json.dumps(receipt))
            typer.echo(
                "Summary saved; note export failed. Run the local export command to recover.",
                err=True,
            )
            raise typer.Exit(code=1) from None
        receipt.update(note=str(note), reused_note=reused)
    typer.echo(json.dumps(receipt))


def _cloud_settings(
    command: str, model: str | None, effort: str | None, included_only: bool
) -> Settings:
    if not included_only:
        raise CodexError("Confirm subscription-only billing with --included-only")
    if not _interactive_terminal():
        raise CodexError(f"Run {command} in a terminal; piped confirmation is not supported")
    if model is None or effort is None:
        raise CodexError("Provide --model and --effort before a cloud step")
    settings = Settings(model, effort, usage_events=_CODEX_USAGE_EVENTS)
    settings.validate()
    return settings


def _confirm_transfer(
    task: str, stage: str, settings: Settings, size: int, contents: str, scope: str
) -> bool:
    typer.echo(
        f"Cloud transfer: task={task}, {stage}, model={settings.model}, effort={settings.effort}, "
        f"speed={'standard' if settings.usage_events else 'default'}, "
        f"request_and_schema_bytes={size}"
    )
    typer.echo(contents)
    typer.echo(
        "Codex has access to your entire writable Codex home and unrestricted host network. "
        "It may reconnect internally. The CLI cannot verify credit balance."
    )
    return typer.confirm(
        f"Send this {scope} to OpenAI Codex, using subscription allowance only?", default=False
    )


def _send_reduce(
    target: tuple[str, Path, Path], settings: Settings, included_only: bool, export_dir: Path
) -> None:
    task, transcript, store = target
    checked_dir = check_export_root(export_dir)

    def confirm(scope: ReduceScope) -> bool:
        return _confirm_transfer(
            task,
            "stage=reduce",
            settings,
            scope.size_bytes,
            f"Includes {scope.map_count} map summaries, {scope.evidence_count} raw evidence rows, "
            "task metadata, prompt and schema. No audio.",
            "reduce package",
        )

    saved = run_reduce(
        task,
        transcript,
        store,
        settings,
        LocalCodex(),
        confirm=confirm,
        included_only=included_only,
        report_usage=_report_usage,
    )
    _finish_summary_import(task, transcript, store, saved, checked_dir)


def _send_map(
    target: tuple[str, Path, Path], chunk: str, settings: Settings, included_only: bool
) -> None:
    task, transcript, store = target

    def confirm(amount: int) -> bool:
        return _confirm_transfer(
            task,
            f"chunk={chunk}",
            settings,
            amount,
            "Includes this chunk's raw transcript and task metadata, prompt and schema.",
            "one chunk",
        )

    result = run_map(
        task,
        chunk,
        transcript,
        store,
        settings,
        LocalCodex(),
        confirm=confirm,
        included_only=included_only,
        report_usage=_report_usage,
    )
    typer.echo(
        json.dumps(
            {
                "validated": str(result),
                "model": settings.model,
                "effort": settings.effort,
            }
        )
    )


_REVIEW_ATTEMPT = (
    "Review local summary usage and recover offline; an earlier attempt could be unresolved "
    "or its receipt unreadable."
)


def _check_workspace_dispatch(target: tuple[str, Path, Path]) -> None:
    """The explicit workspace entry points must honor the same recovery stops."""
    step = supervised_plan(*target, allow_direct=False)["next"]
    if step == "review_attempt":
        raise CodexError(_REVIEW_ATTEMPT)
    if step == "export":
        raise CodexError("A validated result already exists; use local export")
    if step not in ("map", "reduce"):
        raise CodexError("Run episode resume for offline recovery")


def _send_direct(
    target: tuple[str, Path, Path], settings: Settings, included_only: bool, export_dir: Path | None
) -> None:
    checked_dir = None if export_dir is None else check_export_root(export_dir)

    def confirm(scope: DirectScope) -> bool:
        return _confirm_transfer(
            target[0],
            "stage=direct",
            settings,
            scope.size_bytes,
            "Includes the whole one-chunk transcript "
            f"({scope.segment_count} raw segments), task metadata, final-summary prompt "
            "and schema. No audio or map results.",
            "single-chunk final-summary package",
        )

    saved = run_direct(
        *target,
        settings,
        LocalCodex(),
        confirm=confirm,
        included_only=included_only,
        report_usage=_report_usage,
    )
    _finish_summary_import(*target, saved, checked_dir)


@app.command("codex-direct")
def codex_direct_command(
    task_id: TaskTarget,
    model: Annotated[str, typer.Option(help="Explicitly selected Codex model.")],
    effort: Annotated[str, typer.Option(help="Explicitly selected reasoning effort.")],
    included_only: IncludedOnly = False,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    export_dir: Annotated[
        Path | None, typer.Option(help="Also export to an existing private directory.")
    ] = None,
    workspace: UseWorkspace = False,
) -> None:
    """Send one confirmed single-chunk final-summary request."""
    try:
        if not _CODEX_DIRECT_ENABLED:
            raise CodexError("Codex direct is disabled; use the offline direct commands")
        settings = _cloud_settings("codex-direct", model, effort, included_only)
        with _summary_target(task_id, transcript, data_dir, workspace) as target:
            if workspace:
                _check_workspace_dispatch(target)
            _send_direct(target, settings, included_only, export_dir)
    except CodexCancelled as exc:
        typer.echo(str(exc))
    except (OSError, SummaryError, CodexError, EpisodeError, JSONInputError) as exc:
        _codex_fail(exc)


@app.command("codex-reduce")
def codex_reduce_command(
    task_id: TaskTarget,
    model: Annotated[str, typer.Option(help="Explicitly selected Codex model.")],
    effort: Annotated[str, typer.Option(help="Explicitly selected reasoning effort.")],
    export_dir: Annotated[Path, typer.Option(help="Existing trusted private note directory.")],
    included_only: IncludedOnly = False,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Send one explicitly confirmed reduce package and export its validated result."""
    try:
        settings = _cloud_settings("codex-reduce", model, effort, included_only)
        with _summary_target(task_id, transcript, data_dir, workspace) as selection:
            if workspace:
                _check_workspace_dispatch(selection)
            _send_reduce(selection, settings, included_only, export_dir)
    except CodexCancelled as exc:
        typer.echo(str(exc))
    except (OSError, SummaryError, CodexError, EpisodeError, JSONInputError) as exc:
        _codex_fail(exc)


@app.command("codex-map")
def codex_map_command(
    task_id: TaskTarget,
    chunk: str,
    model: Annotated[str, typer.Option(help="Explicitly selected Codex model.")],
    effort: Annotated[str, typer.Option(help="Explicitly selected reasoning effort.")],
    included_only: IncludedOnly = False,
    transcript: TargetTranscript = None,
    data_dir: TargetStore = None,
    workspace: UseWorkspace = False,
) -> None:
    """Send one explicitly confirmed chunk to OpenAI Codex."""
    try:
        settings = _cloud_settings("codex-map", model, effort, included_only)
        with _summary_target(task_id, transcript, data_dir, workspace) as selection:
            if workspace:
                _check_workspace_dispatch(selection)
            _send_map(selection, chunk, settings, included_only)
    except CodexCancelled as exc:
        typer.echo(str(exc))
    except (OSError, SummaryError, CodexError, EpisodeError, JSONInputError) as exc:
        _codex_fail(exc)


def summarize_next_command(
    workspace: Annotated[Path, typer.Argument(help="Prepared private episode workspace.")],
    model: Annotated[str | None, typer.Option(help="Codex model for a cloud step.")] = None,
    effort: Annotated[str | None, typer.Option(help="Reasoning effort for a cloud step.")] = None,
    included_only: IncludedOnly = False,
    export_dir: Annotated[
        Path | None, typer.Option(help="Existing private note directory; required for reduce.")
    ] = None,
) -> None:
    """Select one pending summary step; ask before sending, or export locally."""
    try:
        with episode_summary_target(workspace) as target:
            plan = supervised_plan(*target, allow_direct=_CODEX_DIRECT_ENABLED)
            step = plan["next"]
            if step == "export" and export_dir is not None:
                _finish_summary_import(*target, Path(require_plan_field(plan, "path")), export_dir)
            elif step not in ("direct", "map", "reduce"):
                if step == "review_attempt":
                    typer.echo(f"No request sent. {_REVIEW_ATTEMPT}", err=True)
                elif step != "export":
                    typer.echo(
                        "No request sent. Run episode resume for offline recovery.", err=True
                    )
                typer.echo(json.dumps(plan))
            elif not included_only and model is None and effort is None:
                typer.echo(json.dumps(plan))
            else:
                settings = _cloud_settings("summarize-next", model, effort, included_only)
                if step == "direct":
                    _send_direct(target, settings, included_only, export_dir)
                elif step == "map":
                    _send_map(target, require_plan_field(plan, "chunk"), settings, included_only)
                elif export_dir is None:
                    raise CodexError("Provide --export-dir before a reduce request")
                else:
                    _send_reduce(target, settings, included_only, export_dir)
    except CodexCancelled as exc:
        typer.echo(str(exc))
    except (OSError, SummaryError, CodexError, EpisodeError, JSONInputError) as exc:
        _codex_fail(exc)


def _report_usage(attempt: UsageAttempt, saved: bool) -> None:
    row = attempt.receipt
    elapsed = "unknown" if row.elapsed_ms is None else f"{row.elapsed_ms / 1000:.3f}s"
    typer.echo(
        f"Codex usage {row.request_id}: {row.stage} {row.state}; "
        f"requested_model={row.requested_model}, requested_speed={row.requested_speed}, "
        f"effort={row.effort}, elapsed={elapsed}",
        err=True,
    )
    tokens = row.tokens
    if tokens is None:
        typer.echo(
            "Tokens: total=unknown, input=unknown, output=unknown, cached_input=unknown", err=True
        )
    else:
        uncached = tokens.input_tokens - tokens.cached_input_tokens
        cache_write = tokens.cache_write_input_tokens
        reasoning = tokens.reasoning_output_tokens
        typer.echo(
            f"Tokens: total={tokens.input_tokens + tokens.output_tokens}, "
            f"input={tokens.input_tokens} (uncached={uncached}, "
            f"cached={tokens.cached_input_tokens}), output={tokens.output_tokens}, "
            f"cache_write={cache_write if cache_write is not None else 'unknown'}, "
            f"reasoning={reasoning if reasoning is not None else 'unknown'}",
            err=True,
        )
    price = estimate(row.requested_model, row.requested_speed, tokens)
    value = "unknown" if price is None else f"{price.credits} Codex credits"
    typer.echo(f"Reference price: {value} (not a charge or included-allowance usage)", err=True)
    if saved:
        typer.echo(f"Local receipt: {str(attempt.path)!a}", err=True)
    else:
        typer.echo(
            f"Could not finalize local usage receipt: {str(attempt.path)!a}; "
            "do not resend for telemetry.",
            err=True,
        )


def _interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _codex_fail(exc: OSError | SummaryError | CodexError | EpisodeError | JSONInputError) -> None:
    message = "Cannot read or write task files" if isinstance(exc, OSError) else str(exc)
    typer.echo(f"Summary task failed: {message}", err=True)
    raise typer.Exit(code=1) from None


def _fail(exc: OSError | SummaryError | EpisodeError | JSONInputError) -> None:
    message = "Cannot read or write task files" if isinstance(exc, OSError) else str(exc)
    typer.echo(f"Summary task failed: {message}", err=True)
    raise typer.Exit(code=1) from None


def run_workspace_stage(
    workspace: Path,
    stage: str,
    provider: str,
    model: str | None,
    effort: str | None,
    included_only: bool,
    export_dir: Path | None,
) -> None:
    """Use the existing manual exchange and supervised Codex paths under one lock."""
    try:
        with episode_summary_target(workspace) as target:
            plan = supervised_plan(*target, allow_direct=stage == "direct")
            if plan["next"] != stage:
                raise SummaryError(f"Expected {stage}, next stage is {plan['next']}")
            if provider == "manual":
                if stage == "direct":
                    package = direct_prepare(*target).path
                elif stage == "map":
                    package = map_prepare(*target, require_plan_field(plan, "chunk"))
                else:
                    package = reduce_prepare(*target)
                typer.echo(
                    json.dumps(
                        {"package": str(package), "notice": "Private local package. No upload."}
                    )
                )
                return
            settings = _cloud_settings(f"run-{stage}", model, effort, included_only)
            if stage == "direct":
                if not _CODEX_DIRECT_ENABLED:
                    raise CodexError("Codex direct is disabled")
                _send_direct(target, settings, included_only, export_dir)
            elif stage == "map":
                _send_map(target, require_plan_field(plan, "chunk"), settings, included_only)
            elif export_dir is None:
                raise CodexError("Provide --export-dir before a reduce request")
            else:
                _send_reduce(target, settings, included_only, export_dir)
    except CodexCancelled as exc:
        typer.echo(str(exc))
    except (OSError, SummaryError, CodexError, EpisodeError, JSONInputError) as exc:
        _codex_fail(exc)
