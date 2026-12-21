"""Explicit provider selection for one supervised workspace step."""

import json
import os
import re
import signal
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Annotated, cast

import typer

from autopodcast.commands import summary_cli as summary
from autopodcast.episodes.episode import EpisodeError
from autopodcast.providers.base import ProviderError
from autopodcast.providers.cliproxy import MODEL, URL, LocalRoute
from autopodcast.providers.gateway_usage import Format, Stage
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.summary import SummaryError

if TYPE_CHECKING:
    from autopodcast.episodes.gateway_episode import EpisodeScope
    from autopodcast.episodes.gateway_summary import GatewayApproval, PreviewGateway
    from autopodcast.providers.gateway import GatewaySettings

gateway_app = typer.Typer(no_args_is_help=True, help="Inspect the external Gateway configuration.")


def _settings(model: str | None = None) -> "GatewaySettings":
    try:
        from autopodcast.providers.gateway import GatewaySettings
    except ModuleNotFoundError:
        raise ProviderError("Install the gateway extra to validate settings") from None
    env = os.environ
    local = None
    if directory := env.get("AI_CLIPROXY_DIR"):
        if env.get("AI_API_KEY"):
            raise ProviderError("Unset AI_API_KEY when using AI_CLIPROXY_DIR")
        local = LocalRoute.load(Path(directory))
    url = env.get("AI_BASE_URL", URL if local else "")
    alias = env.get("AI_MODEL", MODEL if local else "")
    key = local.key if local else env.get("AI_API_KEY", "")
    if not (url and alias and key):
        raise ProviderError("Set AI_CLIPROXY_DIR or supply AI_BASE_URL, AI_MODEL and AI_API_KEY")
    if model is not None and model != alias:
        raise ProviderError("Only the configured AI_MODEL is allowed")
    timeout = env.get("AI_TIMEOUT_SECONDS", "300")
    mode = env.get("AI_RESPONSE_FORMAT", "json_schema")
    if not re.fullmatch("[0-9]{1,4}", timeout) or mode not in (
        "json_schema",
        "json_object",
        "text",
    ):
        raise ProviderError("Invalid AI_TIMEOUT_SECONDS or AI_RESPONSE_FORMAT")
    if env.get("AI_MAX_RETRIES", "0") != "0" or env.get("ALLOW_PAID_API", "false") != "false":
        raise ProviderError("Require AI_MAX_RETRIES=0 and ALLOW_PAID_API=false")
    if env.get("ALLOW_CLOUD_EXPORT", "false") not in ("true", "false"):
        raise ProviderError("Invalid ALLOW_CLOUD_EXPORT")
    settings = GatewaySettings(url, key, alias, cast(Format, mode), int(timeout), local)
    endpoint = settings.endpoint()
    if settings.api_key in settings.base_url or settings.api_key in str(endpoint):
        raise ProviderError("Invalid Gateway destination")
    if local:
        settings.verify_local()
    return settings


def _error(error: ProviderError) -> None:
    typer.echo(str(error), err=True)
    raise typer.Exit(1)


@gateway_app.command("status")
def status() -> None:
    """Validate local settings only, without contacting the Gateway."""
    try:
        settings = _settings()
    except ProviderError as exc:
        _error(exc)
        return
    typer.echo(
        "Local CLIProxyAPI settings verified"
        if settings.local
        else "Settings only. Live dispatch disabled without AI_CLIPROXY_DIR"
    )
    typer.echo(
        f"Configured {settings.endpoint()} model={settings.model} format={settings.response_format}"
    )


def _probe(show_model: bool) -> None:
    try:
        settings = _settings()
        from autopodcast.providers.gateway import configured_model_listed

        with settings.live_transport() as transport:
            listed = configured_model_listed(settings, transport)
        if show_model:
            typer.echo(settings.model if listed else "Configured model absent from list")
        else:
            typer.echo("Model list reachable. Inference and billing unverified.")
    except ProviderError as exc:
        _error(exc)


@gateway_app.command("models")
def models() -> None:
    """Check the optional model list for the configured model only."""
    _probe(True)


@gateway_app.command("test")
def test_connection() -> None:
    """Check model-list connectivity without inference."""
    _probe(False)


def _describe(approval: "GatewayApproval") -> None:
    scope = approval.scope
    typer.echo(f"Task {approval.task_id} {approval.stage} {approval.chunk or ''}")
    typer.echo(f"{scope.endpoint} model={scope.model} format={scope.response_format}")
    typer.echo(f"{scope.size_bytes} bytes sha256={scope.body_sha256}")
    contents = {
        "direct": "the entire raw transcript",
        "map": "this chunk's raw transcript",
        "reduce": "map summaries and raw transcript evidence",
    }[approval.stage]
    typer.echo(f"Includes {contents}, task metadata, prompt and schema. No audio.")


def _confirm(approval: "GatewayApproval") -> bool:
    _describe(approval)
    typer.echo(
        "Cloud transfer via CLIProxyAPI v8.1.31 to OpenAI Codex. "
        "Verify one account and no retries or fallback."
    )
    return typer.confirm(
        "Verified upstream, privacy and no paid use, and approve this one transfer?"
    )


def _summary_settings(model: str | None = None) -> "GatewaySettings":
    settings = _settings(model)
    if os.getenv("ALLOW_CLOUD_EXPORT") != "true":
        raise ProviderError("Gateway summary requires ALLOW_CLOUD_EXPORT=true")
    settings.verify_local()
    return settings


def preview_gateway() -> "PreviewGateway":
    settings = _summary_settings()
    from autopodcast.episodes.gateway_summary import PreviewGateway

    return PreviewGateway(settings, None)


def _gateway(workspace: Path, stage: Stage, model: str | None) -> None:
    settings = _summary_settings(model)
    if not summary._interactive_terminal():
        raise ProviderError("Run in a terminal for one-time confirmation")
    from autopodcast.episodes.gateway_summary import run_gateway_next

    with settings.live_transport() as transport:
        saved = run_gateway_next(
            workspace, settings, transport, confirm=_confirm, expected_stage=stage
        )
    typer.echo(f"Validated {stage} result saved at {str(saved)!a}")


def _stage_command(app: typer.Typer, stage: Stage) -> None:
    @app.command(f"run-{stage}", help=f"Run one eligible {stage} step in a prepared workspace.")
    def run(
        workspace: Annotated[Path, typer.Option()],
        provider: Annotated[str | None, typer.Option(help="gateway, codex or manual")] = None,
        model: str | None = None,
        effort: str | None = None,
        included_only: summary.IncludedOnly = False,
        export_dir: Path | None = None,
    ) -> None:
        selected = provider if provider is not None else os.getenv("SUMMARY_PROVIDER")
        try:
            if selected not in ("gateway", "manual", "codex"):
                raise ProviderError(
                    "Select gateway, codex or manual via --provider or SUMMARY_PROVIDER"
                )
            if selected != "codex" and (
                effort is not None or included_only or export_dir is not None
            ):
                raise ProviderError("--effort, --included-only and --export-dir require codex")
            if selected == "gateway":
                _gateway(workspace, stage, model)
                return
            if selected == "manual" and model is not None:
                raise ProviderError("Manual exchange takes no model")
            if stage == "map" and export_dir is not None:
                raise ProviderError("Cannot export a map")
            summary.run_workspace_stage(
                workspace, stage, selected, model, effort, included_only, export_dir
            )
        except ProviderError as exc:
            _error(exc)
        except (OSError, SummaryError, EpisodeError, JSONInputError):
            typer.echo(
                "Workspace step failed. Check episode status before another request.", err=True
            )
            raise typer.Exit(1) from None


def register_stages(app: typer.Typer) -> None:
    for stage in ("direct", "map", "reduce"):
        _stage_command(app, stage)


@gateway_app.command("progress")
def progress(workspace: Annotated[Path, typer.Option()]) -> None:
    """Inspect the local episode plan and recorded Gateway tokens without connecting."""
    from autopodcast.episodes.summary_plan import gateway_progress

    try:
        typer.echo(json.dumps(gateway_progress(workspace)))
    except (OSError, SummaryError, EpisodeError, JSONInputError):
        typer.echo("Unable to verify the local episode.", err=True)
        raise typer.Exit(1) from None


@gateway_app.command("run-episode")
def run_gateway_episode(
    workspace: Annotated[Path, typer.Option()],
    approve_episode: Annotated[
        bool,
        typer.Option(
            "--approve-episode", help="Prompt once for all remaining steps of this episode."
        ),
    ] = False,
) -> None:
    """Continue one prepared episode in the foreground, confirming each transfer by default."""
    from autopodcast.episodes.summary_plan import gateway_progress

    def validated(stage: Stage, chunk: str | None) -> None:
        typer.echo(f"Validated {stage} {chunk or ''}".rstrip())

    stop = Event()

    def confirm_episode(scope: "EpisodeScope") -> bool:
        typer.echo(
            f"Task {scope.task_id} language={scope.language} transcript={scope.transcript_hash}"
        )
        typer.echo(f"{scope.endpoint} model={scope.model} format={scope.response_format}")
        typer.echo(
            f"Remaining requests ({len(scope.steps)}): "
            + ", ".join(chunk or stage for stage, chunk in scope.steps)
        )
        typer.echo(
            "Cloud transfer via CLIProxyAPI v8.1.31 to OpenAI Codex. "
            "Includes remaining raw transcript segments, task metadata, prompts and schemas. "
            "Reduce includes all validated maps and their raw evidence. No audio."
        )
        typer.echo("Ctrl+C stops after the current request. Resuming requires fresh consent.")
        return typer.confirm(
            "Verified account, privacy, no paid use, retries or fallback. "
            "Approve ALL listed requests for this run?"
        )

    try:
        current = gateway_progress(workspace)
        typer.echo(json.dumps(current))
        if current["next"] == "export":
            typer.echo("Already validated. Ready for local export.")
            return
        if current["remaining_requests"] is None:
            raise ProviderError("Resolve the local review or invalid result before continuing.")
        settings = _summary_settings()
        if not summary._interactive_terminal():
            raise ProviderError("Run in a terminal to confirm each transfer")
        from autopodcast.episodes.gateway_episode import run_episode

        with settings.live_transport() as transport:
            if approve_episode:
                previous = signal.getsignal(signal.SIGINT)

                def start(scope: "EpisodeScope") -> bool:
                    if not confirm_episode(scope):
                        return False
                    signal.signal(signal.SIGINT, lambda *_: stop.set())
                    return True

                try:
                    run_episode(
                        workspace,
                        settings,
                        transport,
                        confirm_episode=start,
                        on_validated=validated,
                        stop=stop,
                    )
                finally:
                    signal.signal(signal.SIGINT, previous)
                if stop.is_set():
                    typer.echo("Stop requested. Check progress before resuming.")
            else:
                run_episode(
                    workspace, settings, transport, confirm_step=_confirm, on_validated=validated
                )
        progress(workspace)
    except ProviderError as exc:
        _error(exc)
    except (OSError, SummaryError, EpisodeError, JSONInputError):
        typer.echo("Episode stopped. Check gateway progress before continuing.", err=True)
        raise typer.Exit(1) from None


@gateway_app.command("run-openai")
def run_openai(
    workspace: Annotated[Path, typer.Option()],
    task_token_budget: Annotated[int, typer.Option(min=1, max=2000000)],
) -> None:
    """Paid OpenAI preview. Live workspace dispatch awaits synthetic qualification."""
    _run_openai(workspace, task_token_budget)


def _run_openai(workspace: Path, task_token_budget: int, *, synthetic: bool = False) -> None:
    try:
        import httpx2

        from autopodcast.episodes.episode import episode_summary_target
        from autopodcast.episodes.gateway_summary import run_locked
        from autopodcast.providers.gateway import OPENAI_OUTPUT_LIMIT, OPENAI_URL, GatewaySettings
    except ModuleNotFoundError:
        _error(ProviderError("Install the gateway extra to use OpenAI"))
        return

    def settings() -> GatewaySettings:
        env = os.environ
        if env.get("ALLOW_CLOUD_EXPORT") != "true" or env.get("ALLOW_PAID_API") != "true":
            raise ProviderError("OpenAI requires ALLOW_CLOUD_EXPORT=true and ALLOW_PAID_API=true")
        if (
            any(
                env.get(name)
                for name in (
                    "AI_BASE_URL",
                    "AI_CLIPROXY_DIR",
                    "AI_API_KEY",
                    "AI_MODEL",
                    "AI_RESPONSE_FORMAT",
                    "OPENAI_BASE_URL",
                )
            )
            or env.get("AI_MAX_RETRIES", "0") != "0"
        ):
            raise ProviderError("Clear Gateway overrides and disable retries for direct OpenAI")
        return GatewaySettings(OPENAI_URL, env.get("OPENAI_API_KEY", ""), MODEL, openai=True)

    def allowed(channel: httpx2.BaseTransport) -> bool:
        return synthetic or type(channel) is httpx2.MockTransport

    def approve(approval: "GatewayApproval") -> bool:
        _describe(approval)
        typer.echo(
            f"PAID OpenAI API (separate from Codex). Output limit {OPENAI_OUTPUT_LIMIT}. "
            f"Task token reservations: {approval.previous} + {approval.reserved} "
            f"of {task_token_budget}. Local estimate only, not a dollar cap."
        )
        if not allowed(transport):
            raise ProviderError("Preview only. OpenAI workspace dispatch awaits qualification.")
        answer = typer.prompt(
            "Verify account, server hard limit and data policy. Type PAY for one request",
            default="cancel",
        )
        return bool(answer == "PAY" and settings() == config)

    try:
        config = settings()
        config.endpoint()
        if not summary._interactive_terminal():
            raise ProviderError("Run in a terminal for one-time paid confirmation")
        with (
            episode_summary_target(workspace) as target,
            httpx2.HTTPTransport(verify=True, trust_env=False, retries=0) as transport,
        ):
            saved = run_locked(
                target, config, transport, confirm=approve, openai_budget=task_token_budget
            )
        typer.echo(f"Validated result saved at {str(saved)!a}")
    except ProviderError as exc:
        _error(exc)
    except (OSError, SummaryError, EpisodeError, JSONInputError):
        typer.echo(
            "OpenAI stopped. Check workspace progress and billing before continuing.", err=True
        )
        raise typer.Exit(1) from None
