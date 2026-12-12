"""Keep publication receipts and owner-scoped version visibility."""

import sqlalchemy as sa
from alembic import op

revision = "0002_publications"
down_revision = "0001_catalog"


def upgrade() -> None:
    op.create_table(
        "publications",
        sa.Column("position", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("owner_id", sa.Uuid, nullable=False),
        sa.Column("episode_id", sa.Uuid, nullable=False),
        sa.Column("operation", sa.Uuid, nullable=False),
        sa.Column("checksum", sa.Text, nullable=False),
        sa.Column("manifest", sa.JSON, nullable=True),
        sa.Column("objects", sa.JSON, nullable=True),
        sa.Column("projection", sa.JSON, nullable=True),
        sa.Column("withdrawal", sa.Boolean, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("owner_id", "operation"),
        sa.ForeignKeyConstraint(
            ["owner_id", "episode_id"], ["episodes.owner_id", "episodes.episode_id"]
        ),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE publications IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM publications)")):
        raise RuntimeError("Refusing to drop publication receipts")
    op.drop_table("publications")
