"""Populate an ASCEND bundle and publish the manifest after verifying the payloads."""

from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from autopodcast.datasets.ascend import Ascend, Clip
from autopodcast.datasets.dataset_http import MIB, DatasetError, Download
from autopodcast.datasets.test_data import (
    DownloadSettings,
    Entry,
    Lock,
    Manifest,
    Selection,
    Source,
    Store,
    atomic_write,
    inspect_audio,
    json_bytes,
    sample_paths,
)


def _write_clip(
    store: Store, name: str, clip: Clip, source: Source, previous: Entry | None
) -> Entry:
    audio_path, transcript_path = sample_paths(name)
    store.write(audio_path, clip.audio)
    store.write(transcript_path, clip.transcript)
    entry = Entry(
        source_id=clip.locked.source_id,
        language=clip.locked.language,
        audio_path=audio_path,
        transcript_path=transcript_path,
        audio_sha256=clip.locked.audio_sha256,
        transcript_sha256=clip.locked.transcript_sha256,
        audio=clip.audio_info,
        speaker_id=clip.speaker_id,
        downloaded_at=datetime.now(UTC),
        reference_provenance=source.provenance,
    )
    if previous is not None and (
        previous.source_id,
        previous.audio_sha256,
        previous.transcript_sha256,
    ) == (entry.source_id, entry.audio_sha256, entry.transcript_sha256):
        entry.review_status = previous.review_status
        entry.reviewed_at = previous.reviewed_at
        entry.downloaded_at = previous.downloaded_at
    return entry


def _budget(settings: DownloadSettings, size: int) -> None:
    if size > settings.max_storage_mb * MIB:
        raise DatasetError("Extracted sample storage budget exceeded; raise --max-storage-mb")


def sync(
    store: Store,
    source: Source,
    revision: str,
    selection: Selection,
    settings: DownloadSettings,
    lock: Lock | None,
    *,
    force: bool = False,
    tracked_path: Path | None = None,
    update_lock: bool = False,
) -> tuple[Lock, Manifest, int]:
    http = Download(settings.max_download_mb * MIB, settings.timeout_seconds, settings.max_retries)
    upstream = Ascend(source, revision, selection, http)

    with store.locked(write=True):
        if tracked_path is not None:
            current_lock = read_lock(tracked_path) if tracked_path.is_file() else None
            if current_lock != lock:
                raise DatasetError("The selected lock changed concurrently; rerun the same command")
        store.owned(create=True)
        try:
            local_lock = store.local_lock()
        except (ValidationError, DatasetError):
            if lock is None and not update_lock:
                raise DatasetError(
                    "Local profile lock is invalid. Restore selection.json "
                    "or choose a new workspace."
                ) from None
            local_lock = None
        try:
            previous = store.manifest()
        except (ValidationError, DatasetError):
            previous = None
        if lock is None and local_lock is None and previous is not None and not update_lock:
            raise DatasetError("Local profile lock is missing. Restore selection.json first.")
        if lock is None and not update_lock and local_lock is not None:
            if (
                local_lock.revision != revision
                or local_lock.selection != selection
                or local_lock.repository != source.repository
                or local_lock.license != source.license
            ):
                raise DatasetError("Local selection differs from the pinned profile")
            lock = local_lock
        if lock is not None and not force and not update_lock:
            try:
                verified = store.verify(lock, source)
            except (DatasetError, ValidationError, UnicodeError):
                pass  # Revalidate the individual files against the tracked lock before repair.
            else:
                _budget(settings, store.payload_size(verified))
                return lock, verified, 0

        fetched: dict[str, Clip] = {}
        if lock is None or update_lock:
            upstream.verify_source()
            selected = upstream.select(settings.max_storage_mb * MIB)
            if not selected:
                raise DatasetError(
                    "No eligible ASCEND samples for the selected language and duration"
                )
            lock = Lock(
                repository="CAiRE/ASCEND",
                revision=revision,
                license="CC-BY-SA-4.0",
                selection=selection,
                samples=[clip.locked for clip in selected],
            )
            fetched = {clip.locked.source_id: clip for clip in selected}

        manifest = Manifest(
            source_url=source.url,
            revision=lock.revision,
            split=lock.selection.split,
            license=lock.license,
            attribution=source.attribution,
            samples={},
        )
        restore: list[tuple[str, Clip, Entry | None]] = []
        missing = []
        queued: dict[str, tuple[str, Entry | None]] = {}
        size = 0
        invalidated_reviews = False
        for name, item in lock.named():
            audio_rel, text_rel = sample_paths(name)
            audio = store.matching_bytes(audio_rel, item.audio_sha256)
            transcript = store.matching_bytes(text_rel, item.transcript_sha256)
            old = previous.samples.get(name) if previous else None
            if (
                (audio is None or transcript is None)
                and old is not None
                and old.review_status == "approved"
            ):
                old.review_status = "pending_review"
                old.reviewed_at = None
                invalidated_reviews = True
            current = fetched.get(item.source_id)
            if current is None and not force and old is not None:
                if (
                    audio is not None
                    and transcript is not None
                    and (old.source_id, old.language, old.audio_sha256, old.transcript_sha256)
                    == (item.source_id, item.language, item.audio_sha256, item.transcript_sha256)
                ):
                    current = Clip(
                        item, audio, transcript, inspect_audio(audio, selection), old.speaker_id
                    )
            if current is None:
                missing.append((item, None if force else audio))
                queued[item.source_id] = (name, old)
            else:
                size += current.size
                _budget(settings, size)
                restore.append((name, current, old))

        if missing and not fetched:
            upstream.verify_source()

        # Retire obsolete files before replacing the old ownership record. A retry
        # can still discover every old path if this step is interrupted.
        if local_lock:
            active = {name for name, _ in lock.named()}
            for name, item in local_lock.named():
                if name not in active:
                    store.remove_sample(name, item)

        # Persist the planned selection before publishing its new files and manifest.
        if invalidated_reviews and previous is not None:
            store.write("manifest.json", json_bytes(previous))
        store.write("selection.json", json_bytes(lock))
        for name, clip, prior in restore:
            manifest.samples[name] = _write_clip(store, name, clip, source, prior)
        if missing:
            for clip in upstream.restore(missing):
                name, prior = queued[clip.locked.source_id]
                size += clip.size
                _budget(settings, size)
                manifest.samples[name] = _write_clip(store, name, clip, source, prior)

        store.write("LICENSE.txt", f"{source.license}\n{source.license_url}\n".encode())
        store.write(
            "ATTRIBUTION.md",
            (
                f"# ASCEND\n\n{source.attribution}\n\n"
                f"Source: {source.url}/tree/{lock.revision}\n\n"
                f"License: {source.license} ({source.license_url})\n\n"
                "Subset selection only. Audio and reference text are preserved verbatim.\n"
            ).encode(),
        )
        store.write("manifest.json", json_bytes(manifest))
        verified = store.verify(lock, source)
        if update_lock and tracked_path is not None:
            atomic_write(tracked_path, json_bytes(lock))
        return lock, verified, http.transferred


def read_lock(path: Path) -> Lock:
    try:
        return Lock.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        raise DatasetError(
            "Tracked ASCEND selection missing; regenerate with --update-lock"
        ) from None
    except ValidationError:
        raise DatasetError(
            "Invalid ASCEND lock; restore its previous valid revision from Git"
        ) from None


def require_approved(manifest: Manifest) -> dict[str, Entry]:
    approved = {
        name: entry for name, entry in manifest.samples.items() if entry.review_status == "approved"
    }
    expected = {entry.language for entry in manifest.samples.values()}
    if not approved or {entry.language for entry in approved.values()} != expected:
        raise DatasetError(
            "Approve at least one clip per cached language with make test-data-review"
        )
    return approved
