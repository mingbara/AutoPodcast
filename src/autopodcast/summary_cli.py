"""Local summary exchange and an explicitly supervised Codex command."""

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.codex_provider import CodexCancelled, CodexError, LocalCodex, Settings, run_map
from autopodcast.map_reduce import (
    map_import,
    map_prepare,
    map_repair,
    map_status,
    reduce_import,
    reduce_prepare,
)
from autopodcast.summary import SummaryError
from autopodcast.summary_tasks import (
    import_revision,
    import_summary,
    list_revisions,
    prepare,
    prepare_revision,
)

app = typer.Typer(no_args_is_help=True, help="Prepare, validate and run summary tasks.")
Store = Annotated[Path, typer.Option(help="Trusted private local task storage.")]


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
    task_id: str,
    chunk: str,
    response: Path,
    transcript: Annotated[Path, typer.Option()],
    data_dir: Store = Path("data"),
) -> None:
    """Validate and retain one map response without overwriting it."""
    try:
        path = map_import(task_id, transcript, data_dir, chunk, response)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"validated": str(path)}))


@app.command("map-repair")
def map_repair_command(
    task_id: str,
    chunk: str,
    response: Path,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    output: Annotated[Path, typer.Option(help="New response copy in a trusted private directory.")],
    drop_unmatched: Annotated[
        bool, typer.Option(help="Omit optional quotes with no unique original match.")
    ] = False,
    data_dir: Store = Path("data"),
) -> None:
    """Repair quote citations offline, writing a copy for review and separate import."""
    try:
        reassigned, dropped = map_repair(
            task_id, transcript, data_dir, chunk, response, output, drop_unmatched=drop_unmatched
        )
    except (OSError, SummaryError) as exc:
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


@app.command("reduce-import")
def reduce_import_command(
    task_id: str,
    response: Path,
    transcript: Annotated[Path, typer.Option()],
    data_dir: Store = Path("data"),
) -> None:
    """Validate a reduce response against its maps and original transcript."""
    try:
        path = reduce_import(task_id, transcript, data_dir, response)
    except (OSError, SummaryError) as exc:
        _fail(exc)
        return
    typer.echo(json.dumps({"validated": str(path)}))


@app.command("codex-map")
def codex_map_command(
    task_id: str,
    chunk: str,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    model: Annotated[str, typer.Option(help="Explicitly selected Codex model.")],
    effort: Annotated[str, typer.Option(help="Explicitly selected reasoning effort.")],
    included_only: Annotated[
        bool, typer.Option(help="Confirm credits are zero and auto-reload is off.")
    ] = False,
    data_dir: Store = Path("data"),
) -> None:
    """Send one explicitly confirmed chunk to OpenAI Codex."""
    if not included_only:
        typer.echo(
            "Summary task failed: Confirm subscription-only billing with --included-only", err=True
        )
        raise typer.Exit(code=1)
    if not _interactive_terminal():
        _codex_fail(CodexError("Run codex-map in a terminal; piped confirmation is not supported"))
        return

    def confirm(amount: int) -> bool:
        typer.echo(
            f"Cloud transfer: task={task_id}, chunk={chunk}, model={model}, "
            f"effort={effort}, request_and_schema_bytes={amount}"
        )
        typer.echo("Includes this chunk's raw transcript and task metadata, prompt and schema.")
        typer.echo(
            "Codex has access to your entire writable Codex home and unrestricted host network. "
            "It may reconnect internally. The CLI cannot verify credit balance."
        )
        return typer.confirm(
            "Send this one chunk to OpenAI Codex, using subscription allowance only?", default=False
        )

    try:
        settings = Settings(model, effort)
        result = run_map(
            task_id,
            chunk,
            transcript,
            data_dir,
            settings,
            LocalCodex(),
            confirm=confirm,
            included_only=included_only,
        )
    except CodexCancelled as exc:
        typer.echo(str(exc))
        return
    except (OSError, SummaryError, CodexError) as exc:
        _codex_fail(exc)
        return
    typer.echo(json.dumps({"validated": str(result), "model": model, "effort": effort}))


def _interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _codex_fail(exc: OSError | SummaryError | CodexError) -> None:
    message = (
        str(exc)
        if isinstance(exc, (SummaryError, CodexError))
        else "Cannot read or write task files"
    )
    typer.echo(f"Summary task failed: {message}", err=True)
    raise typer.Exit(code=1) from None


def _fail(exc: OSError | SummaryError) -> None:
    message = str(exc) if isinstance(exc, SummaryError) else "Cannot read or write task files"
    typer.echo(f"Summary task failed: {message}", err=True)
    raise typer.Exit(code=1) from None
