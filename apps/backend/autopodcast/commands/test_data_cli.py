"""Development commands for the local test datasets."""

import json
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import RootModel, ValidationError

from autopodcast.datasets.dataset_http import DatasetError
from autopodcast.datasets.dataset_sync import read_lock, sync
from autopodcast.datasets.test_data import (
    PROJECT,
    DownloadSettings,
    Language,
    Lock,
    Manifest,
    Review,
    Revision,
    Selection,
    Source,
    Split,
    Store,
    load_config,
    profile_id,
)

DatasetName = Literal["ascend", "cs-dialogue"]


def _print_status(store: Store, lock: Lock, source: Source) -> None:
    if not store.owned() or store.manifest() is None:
        typer.echo(
            "No completed local dataset. Run make test-data to download the ASCEND fixtures."
        )
        return
    manifest = store.verify(lock, source)
    for name, entry in manifest.samples.items():
        typer.echo(
            f"{name:12} {entry.language:5} {entry.audio.duration_seconds:6.2f}s "
            f"{entry.review_status:15} {store.path(entry.audio_path)} "
            f"{store.path(entry.transcript_path)}"
        )


def test_data(
    dataset: Annotated[DatasetName, typer.Option(help="Public source to manage.")] = "ascend",
    split: Annotated[Split | None, typer.Option(help="Override the official split.")] = None,
    language: Annotated[Language | None, typer.Option(help="Select one language category.")] = None,
    count: Annotated[
        int | None, typer.Option(min=1, help="Sample count; requires --language.")
    ] = None,
    min_duration: Annotated[
        float | None, typer.Option(help="Minimum clip duration in seconds.")
    ] = None,
    max_duration: Annotated[
        float | None, typer.Option(help="Maximum clip duration in seconds.")
    ] = None,
    output_dir: Annotated[
        Path, typer.Option(help="Workspace within the project's .test-data/.")
    ] = Path(".test-data"),
    revision: Annotated[
        str | None, typer.Option(help="Immutable 40-character dataset commit.")
    ] = None,
    max_download_mb: Annotated[
        int | None, typer.Option(min=1, help="Network body budget in MiB.")
    ] = None,
    max_storage_mb: Annotated[
        int | None, typer.Option(min=1, help="Extracted payload budget in MiB.")
    ] = None,
    offline: Annotated[bool, typer.Option(help="Verify the cache with network disabled.")] = False,
    force: Annotated[
        bool, typer.Option(help="Recheck locked upstream bytes even when cached.")
    ] = False,
    verify: Annotated[
        bool, typer.Option(help="Validate the local cache without network access.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option(help="Print the plan with no writes or network access.")
    ] = False,
    status: Annotated[
        bool, typer.Option(help="List local samples, paths and review status.")
    ] = False,
    review: Annotated[
        bool, typer.Option(help="List clips or record a human review decision.")
    ] = False,
    update_lock: Annotated[
        bool, typer.Option(help="Regenerate the tracked default selection.")
    ] = False,
    sample: Annotated[
        str | None, typer.Option(help="Sample name to record a human decision for.")
    ] = None,
    decision: Annotated[
        Review | None, typer.Option(help="Decision after reviewing audio and transcript.")
    ] = None,
    opt_in_noncommercial: Annotated[
        bool, typer.Option(help="Explicitly request the non-commercial source.")
    ] = False,
    clean: Annotated[
        bool, typer.Option(help="Remove managed data at the selected output location.")
    ] = False,
) -> None:
    """Manage local speech fixtures. Example: podcast-ai test-data --language mixed --count 3."""
    try:
        config = load_config(PROJECT)
        source = config.datasets.get(dataset)
        if source is None:
            raise DatasetError("Dataset is absent from config/datasets.toml")
        if dataset == "cs-dialogue":
            if not opt_in_noncommercial:
                raise DatasetError("CS-Dialogue requires explicit --opt-in-noncommercial")
            raise DatasetError(
                "CS-Dialogue long audio uses split gzip archives without a selective aligned "
                "excerpt index. See dev_docs/TEST_DATA.md."
            )
        if count is not None and language is None:
            raise DatasetError("--count requires --language")
        if (sample is None) != (decision is None):
            raise DatasetError("Use --sample and --decision together after local review")
        reviewing = review or decision is not None
        reads_only = offline or verify or dry_run or status
        if sum((dry_run, status, clean, reviewing, verify or offline)) > 1 or (
            (reads_only or clean or reviewing) and (update_lock or force)
        ):
            raise DatasetError(
                "Choose one compatible download, verification, review or cleanup action"
            )

        default = source.selection
        assert default is not None  # Config validates ASCEND selection.
        selection = Selection.model_validate(
            {
                "split": split if split is not None else default.split,
                "counts": default.counts
                if language is None
                else {language: count if count is not None else default.counts.get(language, 1)},
                "min_duration": min_duration if min_duration is not None else default.min_duration,
                "max_duration": max_duration if max_duration is not None else default.max_duration,
            }
        )
        settings = DownloadSettings.model_validate(
            {
                **config.download.model_dump(),
                "max_download_mb": max_download_mb or config.download.max_download_mb,
                "max_storage_mb": max_storage_mb or config.download.max_storage_mb,
            }
        )
        tracked_path = PROJECT / "config/datasets.lock.json"
        lock = (
            None
            if (update_lock or dry_run) and not tracked_path.is_file() and revision is not None
            else read_lock(tracked_path)
        )
        pinned = (
            RootModel[Revision].model_validate(revision or (lock.revision if lock else None)).root
        )
        standard = selection == default and (lock is None or pinned == lock.revision)
        if update_lock and (
            selection != default or output_dir not in (Path(".test-data"), PROJECT / ".test-data")
        ):
            raise DatasetError(
                "--update-lock uses the default selection and output; edit config first"
            )
        if standard and not update_lock and lock is not None and lock.selection != default:
            raise DatasetError(
                "Tracked lock differs from the configured selection; run --update-lock"
            )
        if not standard and not update_lock:
            lock = None
        store = Store(
            PROJECT, output_dir, None if standard or update_lock else profile_id(pinned, selection)
        )

        if dry_run:
            typer.echo(
                json.dumps(
                    {
                        "source": source.repository,
                        "revision": pinned,
                        "selection": selection.model_dump(),
                        "locked_counts": lock.counts() if lock else None,
                        "output": str(store.directory),
                        "max_download_mib": settings.max_download_mb,
                        "max_storage_mib": settings.max_storage_mb,
                    },
                    sort_keys=True,
                    indent=2,
                )
            )
            return

        if clean or reads_only or reviewing:
            with store.locked(write=clean or decision is not None):
                if clean:
                    store.clean()
                    return
                lock = lock or store.local_lock()
                if lock is None:
                    raise DatasetError("Local selection missing; run the download command first")
                if lock.revision != pinned or lock.selection != selection:
                    raise DatasetError("Local lock differs from the requested profile")
                if status or (review and decision is None):
                    _print_status(store, lock, source)
                    return
                if sample is not None and decision is not None:
                    result = store.review(lock, source, sample, decision)
                    typer.echo(f"{sample}: {result.review_status}")
                    return
                manifest = store.verify(lock, source)
                _print_result(store, lock, manifest, 0)
                return

        locked, manifest, transferred = sync(
            store,
            source,
            pinned,
            selection,
            settings,
            lock,
            force=force,
            tracked_path=tracked_path if standard or update_lock else None,
            update_lock=update_lock,
        )
        _print_result(store, locked, manifest, transferred)
    except DatasetError as exc:
        typer.echo(f"Test data: {exc}", err=True)
        raise typer.Exit(code=1) from None
    except ValidationError:
        typer.echo(
            "Test data: invalid configuration, selection, or local manifest. "
            "Check the CLI arguments and run make test-data to repair local data.",
            err=True,
        )
        raise typer.Exit(code=1) from None
    except (OSError, UnicodeError, ValueError) as exc:
        typer.echo(f"Test data: local I/O or format error ({type(exc).__name__})", err=True)
        raise typer.Exit(code=1) from None


def _print_result(store: Store, lock: Lock, manifest: Manifest, transferred: int) -> None:
    counts = ", ".join(f"{language}={count}" for language, count in sorted(lock.counts().items()))
    seconds = sum(entry.audio.duration_seconds for entry in manifest.samples.values())
    typer.echo(f"ASCEND {lock.selection.split} at {lock.revision}: {counts}")
    typer.echo(
        f"{seconds:.2f}s of audio, {store.payload_size(manifest):,} payload bytes, "
        f"{transferred:,} response-body bytes read"
    )
    if lock.counts() != lock.selection.counts:
        raise DatasetError("Selection shortfall; see the actual counts above")
