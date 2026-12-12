"""Transactional publication and immutable private object storage."""

import base64
import os
import re
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from autopodcast.episodes.episode import _path
from autopodcast.episodes.publication_state import Artifact, Manifest, canonical, digest
from autopodcast.episodes.sync import Receipt, Upload, Withdrawal
from autopodcast.speech.transcript import Transcript
from autopodcast.storage.artifacts import publish_new_file
from autopodcast.storage.catalog import episodes, summaries, transcripts
from autopodcast.storage.catalog import publications as events
from autopodcast.storage.json_input import TRANSCRIPT_JSON_LIMIT, parse_json, read_bounded
from autopodcast.summaries.summary import Manifest as Task
from autopodcast.summaries.summary import ValidatedSummary, resolve
from autopodcast.summaries.summary_tasks import (
    _RESPONSE_LIMIT,
    _VALIDATED_LIMIT,
    _json,
    _package_content,
    _parse,
)


def verify(plan: Manifest, files: dict[str, bytes]) -> ValidatedSummary | None:
    selected = {"summary": plan.summary, "transcript": plan.transcript}
    if not files or set(files) != {k for k, v in selected.items() if v}:
        raise ValueError
    for kind, raw in files.items():
        item = selected[kind]
        if not item or item.size_bytes != len(raw) or item.sha256 != digest(raw):
            raise ValueError
    source = None
    if plan.transcript:
        if (
            plan.transcript.id != plan.source
            or plan.transcript.sha256 != plan.source_hash
            or plan.transcript.schema_version != "1.0"
            or len(files["transcript"]) > TRANSCRIPT_JSON_LIMIT
        ):
            raise ValueError
        source = parse_json(Transcript, files["transcript"])
    if not plan.summary:
        return None
    if plan.summary.schema_version != "2.0" or len(files["summary"]) > _VALIDATED_LIMIT:
        raise ValueError
    saved = _parse(ValidatedSummary, files["summary"])
    summary = saved.summary
    if len(_json(summary.model_dump())) > _RESPONSE_LIMIT + 1:
        raise ValueError
    if summary.transcript_hash != plan.source_hash or summary.coverage.status != "complete":
        raise ValueError
    if source:
        task = Task(
            schema_version="2.0",
            prompt_version="manual-2",
            task_id=summary.task_id,
            episode_id=source.episode_id,
            transcript_id=source.transcript_id,
            transcript_hash=plan.source_hash,
            language=summary.language,
            chunk_ids=_package_content(source)[1],
        )
        if resolve(task, summary, source) != saved:
            raise ValueError
    else:
        if (
            any(len(set(group)) != len(group) for group in summary.citations())
            or len(set(summary.coverage.chunk_ids)) != len(summary.coverage.chunk_ids)
            or any(loc.start_ms < 0 or loc.end_ms < loc.start_ms for loc in saved.locations)
        ):
            raise ValueError
        cited = {sid for group in summary.citations() for sid in group}
        if len(saved.locations) != len(cited) or cited != {
            loc.segment_id for loc in saved.locations
        }:
            raise ValueError
    return saved


class Objects:
    def __init__(self, root: Path):
        self.root = _path(root)
        info = self.root.lstat()
        if (
            self.root.is_symlink()
            or not self.root.is_dir()
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Private object directory required")

    def get(self, key: str) -> bytes:
        if not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError
        return read_bounded(self.root / key, _VALIDATED_LIMIT)

    def put(self, raw: bytes) -> str:
        key = uuid4().hex
        publish_new_file(self.root / key, raw)
        fd = os.open(self.root, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if self.get(key) != raw:
            raise ValueError
        return key


def _revision(
    conn: sa.Connection, table: sa.Table, key: dict[str, UUID], item: Artifact, **extra: UUID | None
) -> None:
    values = dict(**key, revision_id=UUID(item.id))
    conn.execute(
        insert(table)
        .values(
            **values,
            sha256=item.sha256,
            size_bytes=item.size_bytes,
            schema_version=item.schema_version,
            **extra,
        )
        .on_conflict_do_nothing()
    )
    row = conn.execute(sa.select(table).filter_by(**values)).one()
    if (
        row.sha256 != item.sha256
        or row.size_bytes != item.size_bytes
        or any(row._mapping[k] != v for k, v in extra.items())
    ):
        raise ValueError


def receipt(conn: sa.Connection, owner: UUID, operation: UUID) -> Receipt | None:
    row = conn.execute(sa.select(events).filter_by(owner_id=owner, operation=operation)).first()
    if not row or (not row.withdrawal and row.manifest is None):
        return None
    return Receipt(
        operation=operation.hex,
        checksum=row.checksum,
        state="withdrawn" if row.withdrawal else "published",
    )


def apply(engine: sa.Engine, objects: Objects, action: Upload | Withdrawal) -> Receipt:
    plan = action.manifest if isinstance(action, Upload) else action
    owner, episode = UUID(plan.owner), UUID(plan.episode)
    key = dict(owner_id=owner, episode_id=episode)
    operation = UUID(plan.operation if isinstance(plan, Withdrawal) else plan.publication)
    checksum = digest(canonical(plan))
    with engine.begin() as conn:
        # Serialize against garbage collection and concurrent writer retries.
        conn.execute(sa.text("SELECT pg_advisory_xact_lock(7280402)"))
        prior = receipt(conn, owner, operation)
        if prior:
            if prior.checksum != checksum:
                raise ValueError
            return prior
        if conn.scalar(sa.select(events.c.position).filter_by(owner_id=owner, operation=operation)):
            raise ValueError
        latest = conn.execute(
            sa.select(events.c.operation)
            .filter_by(**key)
            .order_by(events.c.position.desc())
            .limit(1)
        ).scalar()
        current = latest.hex if latest else None
        if current != plan.previous and not (
            isinstance(plan, Withdrawal) and current == plan.pending
        ):
            raise ValueError
        conn.execute(insert(episodes).values(**key).on_conflict_do_nothing())
        values: dict[str, Any] = {**key, "operation": operation, "checksum": checksum}
        if isinstance(plan, Withdrawal):
            conn.execute(
                events.update()
                .filter_by(**key)
                .values(manifest=sa.null(), objects=sa.null(), projection=sa.null())
            )
            conn.execute(episodes.update().filter_by(**key).values(title=None, show=None))
            conn.execute(events.insert().values(**values, withdrawal=True))
            return Receipt(operation=operation.hex, checksum=checksum, state="withdrawn")
        if not isinstance(action, Upload) or plan.expires <= time.time():
            raise ValueError
        files = {k: base64.b64decode(v, validate=True) for k, v in action.files.items()}
        saved = verify(plan, files)
        keys = {k: objects.put(raw) for k, raw in files.items()}
        if plan.transcript:
            _revision(conn, transcripts, key, plan.transcript)
        if plan.summary:
            _revision(
                conn,
                summaries,
                key,
                plan.summary,
                transcript_revision_id=UUID(plan.source) if plan.transcript else None,
            )
        conn.execute(episodes.update().filter_by(**key).values(**plan.labels.model_dump()))
        conn.execute(
            events.insert().values(
                **values,
                withdrawal=False,
                manifest=plan.model_dump(),
                objects=keys,
                projection=saved.model_dump() if saved else sa.null(),
            )
        )
        return Receipt(operation=operation.hex, checksum=checksum, state="published")


def collect(engine: sa.Engine, objects: Objects) -> int:
    """Run only against a dedicated store paired with this database."""
    with engine.begin() as conn:
        conn.execute(sa.text("SELECT pg_advisory_xact_lock(7280402)"))
        used = {
            key
            for keys in conn.scalars(sa.select(events.c.objects))
            if keys
            for key in keys.values()
        }
        removed = 0
        for path in objects.root.iterdir():
            if re.fullmatch("[a-f0-9]{32}", path.name) and path.name not in used:
                path.unlink()
                removed += 1
        return removed
