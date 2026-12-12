"""Create the private episode and revision catalog."""

import sqlalchemy as sa
from alembic import op

revision = "0001_catalog"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "episodes",
        sa.Column("owner_id", sa.Uuid, primary_key=True),
        sa.Column("episode_id", sa.Uuid, primary_key=True),
        sa.Column("title", sa.Text),
        sa.Column("show", sa.Text),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    for table in ("transcripts", "summaries"):
        source: list[sa.schema.SchemaItem] = []
        if table == "summaries":
            source = [
                sa.Column("transcript_revision_id", sa.Uuid),
                sa.ForeignKeyConstraint(
                    ["owner_id", "episode_id", "transcript_revision_id"],
                    ["transcripts.owner_id", "transcripts.episode_id", "transcripts.revision_id"],
                    name="summaries_source",
                ),
            ]
        op.create_table(
            table,
            sa.Column("owner_id", sa.Uuid, primary_key=True),
            sa.Column("episode_id", sa.Uuid, primary_key=True),
            sa.Column("revision_id", sa.Uuid, primary_key=True),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("size_bytes", sa.BigInteger, nullable=False),
            sa.Column("schema_version", sa.Text, nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.ForeignKeyConstraint(
                ["owner_id", "episode_id"], ["episodes.owner_id", "episodes.episode_id"]
            ),
            sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=f"{table}_digest"),
            sa.CheckConstraint("size_bytes > 0", name=f"{table}_size"),
            sa.CheckConstraint("btrim(schema_version) <> ''", name=f"{table}_schema"),
            *source,
        )
    op.execute("""
        CREATE FUNCTION reject_catalog_revision_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Catalog revisions are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in ("transcripts", "summaries"):
        op.execute(
            f"CREATE TRIGGER immutable_revision BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_catalog_revision_update()"
        )


def downgrade() -> None:
    # Both revision tables require an episode. Block concurrent inserts before checking.
    op.execute("LOCK TABLE episodes, transcripts, summaries IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM episodes)")):
        raise RuntimeError("Refusing to drop a populated catalog")
    for table in ("summaries", "transcripts", "episodes"):
        op.drop_table(table)
    op.execute("DROP FUNCTION reject_catalog_revision_update()")
