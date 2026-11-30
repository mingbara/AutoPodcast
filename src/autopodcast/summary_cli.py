"""Local manual summary commands; no provider is contacted."""

import json
from pathlib import Path
from typing import Annotated

import typer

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


def _fail(exc: OSError | SummaryError) -> None:
    message = str(exc) if isinstance(exc, SummaryError) else "Cannot read or write task files"
    typer.echo(f"Summary task failed: {message}", err=True)
    raise typer.Exit(code=1) from None
