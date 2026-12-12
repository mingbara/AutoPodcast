"""Project visible owner-scoped publications without disclosing object names."""

from typing import Any
from uuid import UUID

import sqlalchemy as sa

from autopodcast.episodes.episode_preview import _sections
from autopodcast.episodes.publication_state import Manifest, canonical, digest
from autopodcast.speech.transcript import Transcript
from autopodcast.storage.catalog import episodes
from autopodcast.storage.catalog import publications as events
from autopodcast.storage.json_input import parse_json
from autopodcast.storage.library import Objects, verify
from autopodcast.summaries.summary import ValidatedSummary

PAGE = 20


def catalog(conn: sa.Connection, owner: UUID, query: str, after: UUID | None) -> dict[str, object]:
    e = episodes.c
    visible = sa.exists().where(
        events.c.owner_id == owner,
        events.c.episode_id == e.episode_id,
        events.c.manifest.is_not(None),
    )
    stmt = sa.select(e.episode_id, e.title, e.show).where(e.owner_id == owner, visible)
    if after is not None:
        stmt = stmt.where(e.episode_id > after)
    if query:
        stmt = stmt.where(
            sa.or_(
                e.title.icontains(query, autoescape=True), e.show.icontains(query, autoescape=True)
            )
        )
    rows = conn.execute(stmt.order_by(e.episode_id).limit(PAGE + 1)).all()
    return {
        "items": [
            dict(id=row.episode_id.hex, title=row.title, show=row.show) for row in rows[:PAGE]
        ],
        "next": rows[PAGE - 1].episode_id.hex if len(rows) > PAGE else None,
    }


def versions(conn: sa.Connection, owner: UUID, episode: UUID, before: int) -> dict[str, object]:
    c = events.c
    stmt = sa.select(c.operation, c.created_at, c.position).where(
        c.owner_id == owner, c.episode_id == episode, c.manifest.is_not(None)
    )
    if before:
        stmt = stmt.where(c.position < before)
    rows = conn.execute(stmt.order_by(c.position.desc()).limit(PAGE + 1)).all()
    if not rows:
        raise LookupError
    return {
        "items": [
            dict(id=row.operation.hex, created=row.created_at.isoformat()) for row in rows[:PAGE]
        ],
        "next": str(rows[PAGE - 1].position) if len(rows) > PAGE else None,
    }


def checked_files(
    row: sa.Row[Any], objects: Objects
) -> tuple[Manifest, dict[str, bytes], ValidatedSummary | None]:
    plan = Manifest.model_validate(row.manifest)
    if (
        digest(canonical(plan)) != row.checksum
        or plan.episode != row.episode_id.hex
        or plan.owner != row.owner_id.hex
        or plan.publication != row.operation.hex
    ):
        raise ValueError
    if (
        not isinstance(row.objects, dict)
        or not set(row.objects) <= {"summary", "transcript"}
        or not all(isinstance(k, str) for k in row.objects.values())
    ):
        raise ValueError
    files = {name: objects.get(key) for name, key in row.objects.items()}
    return plan, files, verify(plan, files)


def checked_content(row: sa.Row[Any], objects: Objects) -> dict[str, object]:
    plan, files, saved = checked_files(row, objects)
    if (saved.model_dump() if saved else None) != row.projection:
        raise ValueError
    segments = None
    if "transcript" in files:
        source = parse_json(Transcript, files["transcript"])
        segments = [dict(id=s.id, start=s.start_ms, text=s.raw_text) for s in source.segments]
    return {
        "id": plan.publication,
        "title": plan.labels.title,
        "show": plan.labels.show,
        "segments": segments,
        "sections": [s.model_dump() for s in _sections(saved.summary)] if saved else [],
    }


def read(
    conn: sa.Connection, objects: Objects, owner: UUID, episode: UUID, operation: UUID
) -> dict[str, object]:
    row = conn.execute(
        sa.select(events)
        .filter_by(owner_id=owner, episode_id=episode, operation=operation)
        .where(events.c.manifest.is_not(None))
        .with_for_update(read=True)
    ).first()
    if row is None:
        raise LookupError
    return checked_content(row, objects)
