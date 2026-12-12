"""Offline publication journal. Lock the private directory for every transition."""

import hashlib
import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from autopodcast.episodes.episode import EpisodeError, _path, _workspace_lock, list_episodes
from autopodcast.episodes.episode_labels import EpisodeLabels
from autopodcast.episodes.publication import PublicationScope, inspect_files
from autopodcast.storage.artifacts import replace_local_file
from autopodcast.storage.json_input import parse_json, read_bounded
from autopodcast.summaries.summary import Contract, Hash, TaskID

Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Destination = Annotated[str, Field(pattern=r"^https://[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]$")]
LIMIT = 4 * 1024 * 1024


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: Contract) -> bytes:
    return json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()


class Artifact(Contract):
    id: Identifier
    sha256: Hash
    size_bytes: int = Field(gt=0)
    schema_version: Literal["1.0", "2.0"]
    created_at: int


class Manifest(Contract):
    version: Literal[1] = 1
    publication: Identifier
    episode: Identifier
    destination: Destination
    owner: Identifier
    readers: Literal["owner"] = "owner"
    retention: Literal["until withdrawn"] = "until withdrawn"
    previous: Identifier | None
    labels: EpisodeLabels
    transcript: Artifact | None
    summary: Artifact | None
    source: Identifier
    source_hash: Hash
    expires: int


class Journal(Contract):
    version: Literal[1] = 1
    root: str
    task: TaskID
    audio: Hash
    history: list[Manifest]
    revisions: list[Artifact]
    revision: Hash | None
    state: Literal[
        "draft",
        "approved",
        "unknown",
        "reconcile",
        "published",
        "cancelled",
        "withdrawal",
        "withdrawn",
    ]
    acknowledged: Identifier | None
    consent: Hash | None
    attempts: int = Field(default=0, ge=0)
    withdrawal: Identifier | None = None

    @property
    def current(self) -> Manifest:
        return self.history[-1]

    def artifact(
        self, sha: str, size: int, schema: Literal["1.0", "2.0"], *, linked: bool = False
    ) -> Artifact:
        allowed = {m.summary.id for m in self.history if m.summary and bool(m.transcript) == linked}
        for item in self.revisions:
            if schema == "2.0" and item.id not in allowed:
                continue
            if (item.sha256, item.schema_version) == (sha, schema):
                return item
        item = Artifact(
            id=uuid4().hex,
            sha256=sha,
            size_bytes=size,
            schema_version=schema,
            created_at=int(time.time()),
        )
        self.revisions.append(item)
        return item


class Envelope(Contract):
    record: Journal
    checksum: Hash


def save(directory: Path, record: Journal) -> None:
    raw = canonical(Envelope(record=record, checksum=digest(canonical(record))))
    # Preserve room for consent, acknowledgement and withdrawal on the final plan.
    reserve = 256 if record.state == "draft" else 0
    if len(raw) + reserve > LIMIT:
        raise EpisodeError("Publication history is full")
    parse_json(Envelope, raw)
    replace_local_file(directory / (record.current.episode + ".json"), raw)
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def records(directory: Path) -> Iterator[Journal]:
    for path in directory.iterdir():
        if not path.name.endswith(".json"):
            continue
        envelope = parse_json(Envelope, read_bounded(path, LIMIT))
        record = envelope.record
        if (
            not record.history
            or path.name != record.current.episode + ".json"
            or digest(canonical(record)) != envelope.checksum
        ):
            raise EpisodeError("Damaged publication record. Restore the private journal")
        yield record


@contextmanager
def locked(directory: Path) -> Iterator[Path]:
    path = _path(directory)
    with _workspace_lock(path) as fd:
        yield Path(f"/proc/self/fd/{fd}")


def find(directory: Path, episode: str) -> Journal:
    for record in records(directory):
        if record.current.episode == episode:
            return record
    raise EpisodeError("Missing publication record. Reconcile before registering again")


def _snapshot(
    workspace: Path, scope: PublicationScope, revision: str | None
) -> tuple[str, str, EpisodeLabels, dict[str, bytes]]:
    report, audio, files = inspect_files(workspace, scope, revision)
    task = str(report["local_task_id"])
    rows = list_episodes(workspace.parent)
    if any("task_id" not in row for row in rows) or [
        row["workspace"] for row in rows if row["task_id"] == task
    ] != [str(workspace)]:
        raise EpisodeError("Duplicate, unavailable or busy workspace in publication root")
    return task, audio, EpisodeLabels.model_validate(report["labels"]), files


def prepare(
    directory: Path,
    workspace: Path,
    scope: PublicationScope,
    destination: str,
    owner: str,
    revision: str | None = None,
    *,
    register: bool = False,
    hours: int = 24,
) -> Journal:
    workspace = Path("/" + str(_path(workspace)).lstrip("/"))
    root = workspace.parent
    location = Path("/" + str(_path(directory)).lstrip("/"))
    if location.is_relative_to(root) or root.is_relative_to(location):
        raise EpisodeError("Keep the journal and import root separate")
    if not 1 <= hours <= 168:
        raise EpisodeError("Approval window must be 1 to 168 hours")
    with locked(directory) as store:
        task, audio, labels, files = _snapshot(workspace, scope, revision)
        existing = [
            r
            for r in records(store)
            if (r.root, r.task, r.current.destination, r.current.owner)
            == (str(root), task, destination, owner)
        ]
        if not existing and register:
            record = Journal(
                root=str(root),
                task=task,
                audio=audio,
                history=[],
                revisions=[],
                revision=None,
                state="draft",
                acknowledged=None,
                consent=None,
            )
            episode = uuid4().hex
        elif len(existing) == 1 and not register:
            record = existing[0]
            if record.audio != audio or record.state in (
                "approved",
                "unknown",
                "reconcile",
                "withdrawal",
            ):
                raise EpisodeError("Identity conflict or pending publication action")
            episode = record.current.episode
        else:
            raise EpisodeError("Check registration and restore any missing publication records")
        source = record.artifact(digest(files["transcript"]), len(files["transcript"]), "1.0")
        summary = files.get("summary")
        record.history.append(
            Manifest(
                publication=uuid4().hex,
                episode=episode,
                destination=destination,
                owner=owner,
                previous=record.acknowledged,
                labels=labels,
                transcript=None if scope == PublicationScope.SUMMARY else source,
                summary=record.artifact(
                    digest(summary), len(summary), "2.0", linked=scope == PublicationScope.BOTH
                )
                if summary
                else None,
                source=source.id,
                source_hash=source.sha256,
                expires=int(time.time()) + hours * 3600,
            )
        )
        record.revision = revision
        record.state = "draft"
        record.consent = None
        record.attempts = 0
        save(store, record)
        return record


def checked_files(record: Journal, workspace: Path) -> dict[str, bytes]:
    manifest = record.current
    workspace = Path("/" + str(_path(workspace)).lstrip("/"))
    if str(workspace.parent) != record.root:
        raise EpisodeError("Publication root changed")
    scope = PublicationScope.BOTH
    if not manifest.summary:
        scope = PublicationScope.TRANSCRIPT
    elif not manifest.transcript:
        scope = PublicationScope.SUMMARY
    task, audio, labels, files = _snapshot(workspace, scope, record.revision)
    if (
        (task, audio, labels) != (record.task, record.audio, manifest.labels)
        or digest(files["transcript"]) != manifest.source_hash
        or (manifest.summary and digest(files["summary"]) != manifest.summary.sha256)
    ):
        raise EpisodeError("Publication content changed")
    if not manifest.transcript:
        del files["transcript"]
    if manifest.expires <= time.time():
        raise EpisodeError("Publication approval expired")
    return files


def change(
    directory: Path,
    episode: str,
    action: Literal["approve", "cancel", "withdraw"],
    confirmation: str,
    workspace: Path | None = None,
) -> Journal:
    with locked(directory) as store:
        record = find(store, episode)
        expected = digest(canonical(record.current))
        if confirmation != expected:
            raise EpisodeError("Confirm the current publication digest")
        if action == "approve" and record.state == "draft" and workspace is not None:
            checked_files(record, workspace)
            record.state = "approved"
            record.consent = expected
        elif action == "cancel" and record.state in ("draft", "approved"):
            record.state = "cancelled"
            record.consent = None
        elif (
            action == "withdraw"
            and record.state != "withdrawal"
            and (
                record.state in ("unknown", "reconcile")
                or (record.acknowledged is not None and record.acknowledged != record.withdrawal)
            )
        ):
            record.state = "withdrawal"
            record.withdrawal = uuid4().hex
            record.consent = None
            record.attempts = 0
        else:
            raise EpisodeError("Invalid publication transition")
        save(store, record)
        return record
