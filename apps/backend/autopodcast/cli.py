"""Entry point for the future podcast processing CLI."""

import json
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.codex.codex_provider import LocalCodex
from autopodcast.commands.provider_cli import gateway_app, preview_gateway, register_stages
from autopodcast.commands.publication import app as publication_app
from autopodcast.commands.summary_cli import app as summary_app
from autopodcast.commands.summary_cli import summarize_next_command
from autopodcast.commands.test_data_cli import test_data
from autopodcast.episodes.episode import (
    EpisodeError,
    advance_episode,
    create_workspace,
    episode_status,
    list_episodes,
    rename_episode,
)
from autopodcast.episodes.episode import Model as EpisodeModel
from autopodcast.episodes.episode_preview import open_episode_preview
from autopodcast.episodes.publication import PublicationScope, publication_preview
from autopodcast.exports.obsidian import export_note
from autopodcast.media.audio import AudioError
from autopodcast.media.ingestion import IngestionError, ingest_file
from autopodcast.preview_server import serve_preview
from autopodcast.providers.base import ProviderError
from autopodcast.speech.asr import ASRBackend, ASRError, transcribe_pcm
from autopodcast.speech.checkpoint import CheckpointError, checkpoint_status
from autopodcast.speech.sherpa_backend import RUNTIME_VERSION
from autopodcast.speech.subtitle_files import SubtitleFileError, write_subtitles
from autopodcast.speech.transcription import (
    TranscriptionOutputError,
    check_output_path,
    transcribe_file_with_info,
)
from autopodcast.speech.whisper_asr import WhisperSmallBackend
from autopodcast.speech.xasr import XASRBackend
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.summary import SummaryError

app = typer.Typer(no_args_is_help=True, help="Local-first podcast intelligence tools.")
app.command("test-data")(test_data)
register_stages(summary_app)
app.add_typer(gateway_app, name="gateway")
app.add_typer(summary_app, name="summary")
app.add_typer(publication_app, name="publication")
episode_app = typer.Typer(no_args_is_help=True, help="Prepare and resume local episodes.")
episode_app.command("summarize-next")(summarize_next_command)
app.add_typer(episode_app, name="episode")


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


@app.command("checkpoint-status")
def checkpoint_status_command(
    checkpoint: Annotated[Path, typer.Argument(help="Existing private checkpoint.json file.")],
) -> None:
    """Check saved window records without rerunning ASR or decoding the audio."""
    try:
        report = checkpoint_status(checkpoint)
    except (OSError, CheckpointError) as exc:
        reason = str(exc) if isinstance(exc, CheckpointError) else "Cannot read checkpoint files"
        typer.echo(f"Checkpoint check failed: {reason}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(json.dumps(report))


class ASRModel(StrEnum):
    XASR = "x-asr"
    WHISPER_SMALL = "whisper-small"


Model = Annotated[ASRModel, typer.Option(help="Select a supported, already provisioned CPU model.")]
ModelDir = Annotated[Path, typer.Option(help="Local directory for the selected model's files.")]


def _asr_backend(model: ASRModel, directory: Path) -> ASRBackend:
    if model == ASRModel.WHISPER_SMALL:
        return WhisperSmallBackend(directory)
    return XASRBackend(directory)


Workspace = Annotated[Path, typer.Argument(help="Private local episode workspace.")]


def _episode_run(
    workspace: Path, model_dir: Path | None, *, prepare_next: bool, export_dir: Path | None
) -> None:
    def backend_factory(model: EpisodeModel) -> ASRBackend:
        if model_dir is None:
            raise EpisodeError("Transcription is unfinished; pass --model-dir to resume it")
        return _asr_backend(ASRModel(model), model_dir)

    try:
        result = advance_episode(
            workspace, backend_factory, prepare_next=prepare_next, export_dir=export_dir
        )
    except (
        ASRError,
        AudioError,
        CheckpointError,
        IngestionError,
        TranscriptionOutputError,
        EpisodeError,
        JSONInputError,
        SummaryError,
        OSError,
    ) as exc:
        reason = "Cannot read or write episode files" if isinstance(exc, OSError) else str(exc)
        typer.echo(f"Episode processing failed: {reason}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(json.dumps(result))


@episode_app.command("prepare")
def episode_prepare_command(
    source: Annotated[Path, typer.Argument(help="Local audio file to ingest and transcribe.")],
    workspace: Workspace,
    model_dir: ModelDir,
    model: Model = ASRModel.XASR,
    language: Annotated[str, typer.Option(help="Requested summary language.")] = "zh-TW",
    title: Annotated[str | None, typer.Option(help="Local display title of the episode.")] = None,
    show: Annotated[str | None, typer.Option(help="Local display name of the show.")] = None,
) -> None:
    """Create a workspace, transcribe, and prepare the first local summary package."""
    try:
        selected: EpisodeModel = "whisper-small" if model == ASRModel.WHISPER_SMALL else "x-asr"
        workspace = create_workspace(source, workspace, selected, language, title=title, show=show)
    except (EpisodeError, IngestionError, OSError) as exc:
        reason = "Cannot create episode workspace" if isinstance(exc, OSError) else str(exc)
        typer.echo(f"Episode preparation failed: {reason}", err=True)
        raise typer.Exit(code=1) from None
    _episode_run(workspace, model_dir, prepare_next=True, export_dir=None)


@episode_app.command("list")
def episode_list_command(
    root: Annotated[Path, typer.Argument(help="Parent of episode workspaces.")] = Path("data"),
) -> None:
    """List immediate local workspaces; use status to verify an individual episode."""
    try:
        rows = list_episodes(root)
    except (EpisodeError, OSError) as exc:
        _episode_metadata_fail(exc)
        return
    typer.echo(json.dumps({"episodes": rows}))


@episode_app.command("rename")
def episode_rename_command(
    workspace: Workspace,
    title: Annotated[
        str | None, typer.Option(help="New title; use an empty string to clear.")
    ] = None,
    show: Annotated[
        str | None, typer.Option(help="New show; use an empty string to clear.")
    ] = None,
) -> None:
    """Update local names without reprocessing or modifying existing notes."""
    try:
        labels = rename_episode(workspace, title=title, show=show)
    except (EpisodeError, JSONInputError, SummaryError, OSError) as exc:
        _episode_metadata_fail(exc)
        return
    typer.echo(json.dumps(labels.model_dump()))


def _episode_metadata_fail(exc: EpisodeError | JSONInputError | SummaryError | OSError) -> None:
    reason = "Cannot read or write episode files" if isinstance(exc, OSError) else str(exc)
    typer.echo(f"Episode metadata failed: {reason}", err=True)
    raise typer.Exit(code=1) from None


@episode_app.command("publication-preview")
def publication_preview_command(
    workspace: Workspace,
    scope: Annotated[PublicationScope, typer.Option(help="Files to inspect locally.")],
    revision: Annotated[str | None, typer.Option(help="Saved summary revision ID.")] = None,
) -> None:
    """Check candidate files offline. This never approves or sends data."""
    try:
        report = publication_preview(workspace, scope, revision)
    except (EpisodeError, JSONInputError, SummaryError, IngestionError, OSError) as exc:
        reason = "Cannot read episode files" if isinstance(exc, OSError) else str(exc)
        typer.echo(f"Publication preview failed: {reason}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(json.dumps(report))


@episode_app.command("status")
def episode_status_command(workspace: Workspace) -> None:
    """Inspect saved episode progress without running stages or writing files."""
    try:
        report = episode_status(workspace)
    except (CheckpointError, EpisodeError, JSONInputError, SummaryError, OSError) as exc:
        reason = "Cannot read episode files" if isinstance(exc, OSError) else str(exc)
        typer.echo(f"Episode status failed: {reason}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(json.dumps(report))


@episode_app.command("preview")
def episode_preview_command(
    workspaces: Annotated[
        list[Path] | None, typer.Argument(help="Completed local workspaces to show.")
    ] = None,
    port: Annotated[
        int, typer.Option(min=0, max=65535, help="Loopback port; 0 picks a free port.")
    ] = 8765,
    import_dir: Annotated[
        Path | None, typer.Option(help="Existing private directory; opts in to local audio upload.")
    ] = None,
    model_dir: Annotated[
        Path | None, typer.Option(help="Provisioned X-ASR directory; enables local transcription.")
    ] = None,
    codex: Annotated[
        bool, typer.Option(help="Opt in to browser Codex summaries and Standard token capture.")
    ] = False,
    gateway: Annotated[
        bool,
        typer.Option("--gateway", help="Enable supervised CLIProxyAPI cloud summaries in React."),
    ] = False,
    react_ui: Annotated[
        bool,
        typer.Option("--react", help="Require the React library and fail if assets are missing."),
    ] = False,
    native_ui: Annotated[
        bool,
        typer.Option("--native", help="Open the native JavaScript preview without React."),
    ] = False,
) -> None:
    """Preview episodes using React when bundled, otherwise native JavaScript."""
    try:
        if react_ui and native_ui:
            raise EpisodeError("Choose either --react or --native")
        if gateway:
            if native_ui or import_dir is None:
                raise EpisodeError("Browser Gateway requires --import-dir and React")
            react_ui = True
        if codex and import_dir is None:
            raise EpisodeError("Browser Codex requires --import-dir")
        if model_dir is not None and (import_dir is None or not model_dir.is_dir()):
            raise EpisodeError("Use --model-dir with --import-dir and an existing X-ASR directory")

        def local_backend(model: EpisodeModel) -> ASRBackend:
            assert model_dir is not None
            return _asr_backend(ASRModel(model), model_dir)

        serve_preview(
            workspaces or [],
            port,
            lambda url: typer.echo(f"Open {url} (Ctrl+C to stop)"),
            import_dir=import_dir,
            backend=local_backend if model_dir is not None else None,
            summary_runner=LocalCodex() if codex else None,
            summary_usage_events=codex,
            gateway=preview_gateway() if gateway else None,
            react_ui=react_ui if react_ui or native_ui else None,
        )
    except KeyboardInterrupt:
        return
    except (
        ProviderError,
        EpisodeError,
        IngestionError,
        JSONInputError,
        SummaryError,
        OSError,
    ) as exc:
        reason = "Cannot start preview or read workspace" if isinstance(exc, OSError) else str(exc)
        typer.echo(f"Episode preview failed: {reason}", err=True)
        raise typer.Exit(code=1) from None


@episode_app.command("preview-data")
def episode_preview_data_command(workspace: Workspace) -> None:
    """Read a validated episode as private, versioned playback data."""
    try:
        with open_episode_preview(workspace) as (preview, _):
            payload = preview.model_dump_json()
    except (EpisodeError, IngestionError, JSONInputError, SummaryError, OSError) as exc:
        reason = "Cannot read episode files" if isinstance(exc, OSError) else str(exc)
        typer.echo(f"Episode preview failed: {reason}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(payload)


@episode_app.command("resume")
def episode_resume_command(
    workspace: Workspace,
    model_dir: Annotated[
        Path | None, typer.Option(help="Matching local model directory, only if ASR is unfinished.")
    ] = None,
    prepare_next: Annotated[
        bool, typer.Option(help="Prepare the next eligible map or reduce package locally.")
    ] = False,
    export_dir: Annotated[
        Path | None, typer.Option(help="Export an already validated summary to this directory.")
    ] = None,
) -> None:
    """Continue local episode stages and locate the next summary step without uploading."""
    _episode_run(workspace, model_dir, prepare_next=prepare_next, export_dir=export_dir)


@app.command("asr-check")
def asr_check(model_dir: ModelDir, model: Model = ASRModel.XASR) -> None:
    """Check the local model and runtime using synthetic silence; write no transcript."""
    try:
        backend = _asr_backend(model, model_dir)
        # One second of 16 kHz mono signed 16-bit PCM; no user audio is needed.
        result = transcribe_pcm(
            bytes(32_000), backend, episode_id="asr-check", transcript_id="smoke"
        )
    except ASRError as exc:
        typer.echo(f"ASR check failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(
        json.dumps(
            {
                "model": result.asr_model,
                "sherpa_onnx_version": RUNTIME_VERSION,
                "synthetic_pcm_ms": 1000,
                "status": "passed",
            }
        )
    )


@app.command()
def transcribe(
    source: Annotated[Path, typer.Argument(help="Local audio file to transcribe.")],
    model_dir: ModelDir,
    output: Annotated[Path, typer.Option(help="New transcript JSON file; never overwritten.")],
    data_dir: Annotated[
        Path, typer.Option(help="Trusted local audio storage; defaults to ./data.")
    ] = Path("data"),
    checkpoint: Annotated[
        Path | None, typer.Option(help="Private checkpoint file for resume.")
    ] = None,
    model: Model = ASRModel.XASR,
) -> None:
    """Transcribe local audio with a provisioned CPU model; defaults to X-ASR."""
    try:
        check_output_path(output)
        backend = _asr_backend(model, model_dir)
        result = transcribe_file_with_info(
            source, output, data_dir, backend, checkpoint_path=checkpoint
        )
        audio, transcript = result.audio, result.transcript
    except (ASRError, AudioError, CheckpointError, IngestionError, TranscriptionOutputError) as exc:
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


@app.command("subtitles")
def subtitles_command(
    transcript: Annotated[Path, typer.Argument(help="Existing transcript JSON.")],
    output: Annotated[Path, typer.Option(help="New .srt or .vtt file in a private directory.")],
) -> None:
    """Write subtitles from an existing transcript without running ASR."""
    try:
        write_subtitles(transcript, output)
    except (JSONInputError, SubtitleFileError, OSError) as exc:
        message = (
            "Cannot read transcript or write subtitles" if isinstance(exc, OSError) else str(exc)
        )
        typer.echo(f"Subtitle export failed: {message}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(json.dumps({"output": str(output)}))


@app.command("export")
def export_command(
    task_id: str,
    transcript: Annotated[Path, typer.Option(help="Unchanged original transcript JSON.")],
    export_dir: Annotated[
        Path, typer.Option(help="Existing trusted private note directory.")
    ] = Path("exports"),
    data_dir: Annotated[Path, typer.Option(help="Trusted local task storage.")] = Path("data"),
    revision: Annotated[
        str | None, typer.Option(help="Export a saved summary revision ID.")
    ] = None,
) -> None:
    """Export a validated summary or revision to an Obsidian Markdown note."""
    try:
        path, reused = export_note(task_id, transcript, data_dir, export_dir, revision=revision)
    except (OSError, SummaryError) as exc:
        message = str(exc) if isinstance(exc, SummaryError) else "Cannot read or write export files"
        typer.echo(f"Export failed: {message}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(json.dumps({"path": str(path), "reused": reused}))


def main() -> None:
    app()
