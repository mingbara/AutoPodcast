"""Entry point for the future podcast processing CLI."""

import json
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.asr import ASRError
from autopodcast.audio import AudioError
from autopodcast.ingestion import IngestionError, ingest_file
from autopodcast.summary_cli import app as summary_app
from autopodcast.test_data_cli import test_data
from autopodcast.transcription import (
    TranscriptionOutputError,
    check_output_path,
    transcribe_file_with_info,
)
from autopodcast.xasr import XASRBackend

app = typer.Typer(no_args_is_help=True, help="Local-first podcast intelligence tools.")
app.command("test-data")(test_data)
app.add_typer(summary_app, name="summary")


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


@app.command()
def transcribe(
    source: Annotated[Path, typer.Argument(help="Local audio file to transcribe.")],
    model_dir: Annotated[Path, typer.Option(help="Directory containing the pinned X-ASR model.")],
    output: Annotated[Path, typer.Option(help="New transcript JSON file; never overwritten.")],
    data_dir: Annotated[
        Path, typer.Option(help="Trusted local audio storage; defaults to ./data.")
    ] = Path("data"),
) -> None:
    """Transcribe local audio with the provisioned X-ASR model on CPU."""
    try:
        check_output_path(output)
        backend = XASRBackend(model_dir)
        result = transcribe_file_with_info(source, output, data_dir, backend)
        audio, transcript = result.audio, result.transcript
    except (ASRError, AudioError, IngestionError, TranscriptionOutputError) as exc:
        typer.echo(f"Transcription failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(
        json.dumps(
            {
                "audio_sha256": audio.sha256,
                "transcript_id": transcript.transcript_id,
                "output": str(output),
                "segments": len(transcript.segments),
                "reused_audio": audio.reused,
                "cleanup_warning": audio.cleanup_warning,
                "duration_check": "checked" if result.duration_checked else "unavailable",
            }
        )
    )


def main() -> None:
    app()
