"""Upgrade only the local Compose catalog, with no ambient libpq settings."""

import os
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config


def main() -> None:
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    socket = Path(os.environ["DEV_SOCKET_DIR"])
    if not socket.is_absolute() or "," in str(socket) or not (socket / ".s.PGSQL.5432").is_socket():
        raise RuntimeError("Expected a local Compose socket")
    url = sa.URL.create(
        "postgresql+psycopg",
        username="autopodcast_dev",
        database="autopodcast_dev",
        query={"host": str(socket)},
    )
    with sa.create_engine(url).begin() as connection:
        if connection.scalar(sa.text("SHOW listen_addresses")) != "":
            raise RuntimeError("Refusing to migrate a TCP-enabled database")
        config = Config(attributes={"connection": connection})
        config.set_main_option("script_location", str(Path(__file__).parent).replace("%", "%%"))
        command.upgrade(config, "head")


if __name__ == "__main__":
    main()
