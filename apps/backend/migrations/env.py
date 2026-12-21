"""Run migrations only on an explicitly supplied PostgreSQL connection."""

from alembic import context
from sqlalchemy import Connection

from autopodcast.storage.catalog import metadata

connection = context.config.attributes.get("connection")
if not isinstance(connection, Connection) or connection.dialect.name != "postgresql":
    raise RuntimeError("Supply a PostgreSQL connection via Alembic Config.attributes")

context.configure(connection=connection, target_metadata=metadata, compare_server_default=True)
with context.begin_transaction():
    context.run_migrations()
