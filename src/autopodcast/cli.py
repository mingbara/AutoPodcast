"""Entry point for the future podcast processing CLI."""

import json
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.ingestion import IngestionError, ingest_file
from autopodcast.test_data_cli import test_data

app = typer.Typer(no_args_is_help=True, help="Local-first podcast intelligence tools.")
app.command("test-data")(test_data)


@app.callback()
def callback() -> None:
    """Manage podcast processing tasks."""


@app.command()
def version() -> None:
    """Display the installed application version."""
    from importlib.metadata import version as package_version

    typer.echo(f"autopodcast {package_version('autopodcast')}")


@app.command()
def ingest(
    source: Annotated[Path, typer.Argument(help="Local file to copy into storage.")],
    data_dir: Annotated[
        Path, typer.Option(help="Trusted local data directory; defaults to ./data.")
    ] = Path("data"),
    max_mib: Annotated[
        int, typer.Option(min=1, help="Maximum file size in MiB (1 MiB = 1048576 bytes).")
    ] = 1024,
) -> None:
    """Store local file bytes by SHA-256; media validation is not yet implemented."""
    try:
        result = ingest_file(source, data_dir, max_bytes=max_mib * 1024 * 1024)
    except IngestionError as exc:
        typer.echo(f"Ingestion failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        json.dumps(
            {
                "sha256": result.sha256,
                "size_bytes": result.size_bytes,
                "path": str(result.path),
                "reused": result.reused,
                "cleanup_warning": result.cleanup_warning,
            }
        )
    )


def main() -> None:
    app()
