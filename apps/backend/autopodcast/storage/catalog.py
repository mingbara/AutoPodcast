"""PostgreSQL metadata for the private library. Importing it opens no connection."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa

metadata = sa.MetaData()


def _episode_key() -> tuple[sa.Column[UUID], sa.Column[UUID]]:
    return (
        sa.Column("owner_id", sa.Uuid, primary_key=True),
        sa.Column("episode_id", sa.Uuid, primary_key=True),
    )


def _created_at() -> sa.Column[datetime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


episodes = sa.Table(
    "episodes",
    metadata,
    *_episode_key(),
    sa.Column("title", sa.Text),
    sa.Column("show", sa.Text),
    _created_at(),
)


def _revision(table: str, *extra: sa.schema.SchemaItem) -> sa.Table:
    return sa.Table(
        table,
        metadata,
        *_episode_key(),
        sa.Column("revision_id", sa.Uuid, primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("schema_version", sa.Text, nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["owner_id", "episode_id"], ["episodes.owner_id", "episodes.episode_id"]
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=f"{table}_digest"),
        sa.CheckConstraint("size_bytes > 0", name=f"{table}_size"),
        sa.CheckConstraint("btrim(schema_version) <> ''", name=f"{table}_schema"),
        *extra,
    )


transcripts = _revision("transcripts")
summaries = _revision(
    "summaries",
    # A summary-only publication still needs its own episode FK above.
    sa.Column("transcript_revision_id", sa.Uuid, nullable=True),
    sa.ForeignKeyConstraint(
        ["owner_id", "episode_id", "transcript_revision_id"],
        ["transcripts.owner_id", "transcripts.episode_id", "transcripts.revision_id"],
        name="summaries_source",
    ),
)

publications = sa.Table(
    "publications",
    metadata,
    sa.Column("position", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("owner_id", sa.Uuid, nullable=False),
    sa.Column("episode_id", sa.Uuid, nullable=False),
    sa.Column("operation", sa.Uuid, nullable=False),
    sa.Column("checksum", sa.Text, nullable=False),
    sa.Column("manifest", sa.JSON, nullable=True),
    sa.Column("objects", sa.JSON, nullable=True),
    sa.Column("projection", sa.JSON, nullable=True),
    sa.Column("withdrawal", sa.Boolean, nullable=False),
    _created_at(),
    sa.UniqueConstraint("owner_id", "operation"),
    sa.ForeignKeyConstraint(
        ["owner_id", "episode_id"], ["episodes.owner_id", "episodes.episode_id"]
    ),
)
