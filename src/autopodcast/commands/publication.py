"""Explicit offline publication controls."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from autopodcast.episodes.episode import EpisodeError
from autopodcast.episodes.publication import PublicationScope
from autopodcast.episodes.publication_state import (
    Journal,
    canonical,
    change,
    digest,
    find,
    locked,
    prepare,
)
from autopodcast.media.ingestion import IngestionError

app = typer.Typer(no_args_is_help=True)
Confirm = Annotated[str, typer.Option(help="Exact manifest SHA-256 from publication status.")]


@contextmanager
def errors() -> Iterator[None]:
    try:
        yield
    except EpisodeError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    except (OSError, ValueError, IngestionError):
        typer.echo(
            "Check private directories, publication settings and saved record integrity", err=True
        )
        raise typer.Exit(code=1) from None


def show(record: Journal) -> None:
    import json

    typer.echo(
        json.dumps(
            {
                "manifest": record.current.model_dump(),
                "digest": digest(canonical(record.current)),
                "state": record.state,
                "acknowledged": record.acknowledged,
                "revision": record.revision,
                "summary_may_include_quotes": record.current.summary is not None,
                "includes_audio_derived_id": True,
                "includes_task_and_segment_ids": record.current.summary is not None,
                "remote_may_still_be_readable": record.state
                in ("unknown", "reconcile", "withdrawal")
                or (record.acknowledged is not None and record.acknowledged != record.withdrawal),
                "earlier_versions_visible_until_withdrawal": True,
                "withdrawal_scope": "entire episode including summaries and quotations",
            }
        )
    )


@app.command()
def plan(
    journal: Path,
    workspace: Path,
    destination: str,
    owner: str,
    scope: PublicationScope,
    revision: str | None = None,
    hours: int = 24,
    register: bool = False,
) -> None:
    """Create an offline plan. Register only a confirmed new destination and episode."""
    with errors():
        show(
            prepare(
                journal,
                workspace,
                scope,
                destination,
                owner,
                revision,
                register=register,
                hours=hours,
            )
        )


@app.command()
def status(journal: Path, episode: str) -> None:
    with errors(), locked(journal) as store:
        show(find(store, episode))


@app.command()
def approve(journal: Path, episode: str, workspace: Path, confirm: Confirm) -> None:
    """Authorize only this manifest until its expiry. No network access."""
    with errors():
        show(change(journal, episode, "approve", confirm, workspace))


@app.command()
def cancel(journal: Path, episode: str, confirm: Confirm) -> None:
    """Cancel the unsent plan. Already published content remains available."""
    with errors():
        show(change(journal, episode, "cancel", confirm))


@app.command()
def withdraw(journal: Path, episode: str, confirm: Confirm) -> None:
    """Queue withdrawal of the whole episode including all summaries. Remote access may continue."""
    with errors():
        show(change(journal, episode, "withdraw", confirm))


@app.command("sync")
def sync_command(
    journal: Path, episode: str, destination: str, workspace: Path | None = None
) -> None:
    """Run one approved action over HTTPS with a destination-specific publisher token."""
    import getpass
    import sys

    from autopodcast.episodes.sync import https, sync

    with errors():
        if not sys.stdin.isatty():
            raise EpisodeError("Publisher token requires an interactive terminal")
        token = getpass.getpass("Publisher token for reviewed destination: ")
        show(sync(journal, episode, destination, workspace, https(token)))
