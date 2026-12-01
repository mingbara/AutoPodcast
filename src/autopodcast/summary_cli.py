"""Local manual summary commands; no provider is contacted."""

import json
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.map_reduce import map_import, map_prepare, reduce_import, reduce_prepare
from autopodcast.summary import SummaryError
from autopodcast.summary_tasks import import_summary, prepare

app = typer.Typer(no_args_is_help=True, help="Prepare and validate local manual summary tasks.")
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


def _fail(exc: OSError | SummaryError) -> None:
    message = str(exc) if isinstance(exc, SummaryError) else "Cannot read or write task files"
    typer.echo(f"Summary task failed: {message}", err=True)
    raise typer.Exit(code=1) from None
