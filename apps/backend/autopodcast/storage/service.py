"""Private service entry point. Provision secrets, migration and TLS proxy separately."""

import argparse
import os
import stat
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import sqlalchemy as sa
import uvicorn
from fastapi import FastAPI
from pydantic import Field, SecretStr
from sqlalchemy.exc import SQLAlchemyError

from autopodcast.episodes.episode import _path
from autopodcast.episodes.publication_state import Destination, Identifier
from autopodcast.storage.api import Grant, create_app
from autopodcast.storage.catalog import publications
from autopodcast.storage.json_input import parse_json, read_bounded
from autopodcast.storage.library import Objects
from autopodcast.storage.reading import checked_files
from autopodcast.summaries.summary import Contract, Hash


class Access(Contract):
    owner: Identifier
    role: Literal["publisher", "reader"]
    expires: int


class Settings(Contract):
    origin: Destination
    database: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    user: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    password: SecretStr = Field(min_length=1)
    host: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]*$")
    port: int = Field(default=5432, gt=0, le=65535)
    ca: str
    objects: str
    reader: str
    grants: Annotated[dict[Hash, Access], Field(min_length=1)]


def trusted_file(path: Path) -> None:
    info = _path(path).lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid not in (0, os.geteuid())
        or info.st_mode & 0o022
    ):
        raise ValueError("Expected trusted regular file")


def settings(path: Path) -> Settings:
    path = _path(path)
    info = path.lstat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Private config required")
    config = parse_json(Settings, read_bounded(path, 1024 * 1024))
    for item in (config.ca, config.objects, config.reader):
        target = Path(item)
        if not target.is_absolute() or _path(target).is_symlink():
            raise ValueError("Expected absolute trusted paths")
    trusted_file(Path(config.ca))
    reader = Path(config.reader).resolve()
    objects = Path(config.objects).resolve()
    if (
        reader.is_relative_to(objects)
        or objects.is_relative_to(reader)
        or path.resolve().is_relative_to(reader)
        or path.resolve().is_relative_to(objects)
    ):
        raise ValueError("Separate private files from reader assets")
    for name in ("reader.html", "assets/reader.js", "assets/reader.css"):
        asset = reader / name
        trusted_file(asset)
        if asset.samefile(path) or asset.samefile(config.ca) or asset.stat().st_nlink != 1:
            raise ValueError("Separate private files from reader assets")
    return config


def connect(config: Settings) -> sa.Engine:
    if any(name.startswith("PG") for name in os.environ):
        raise ValueError("Remove ambient PostgreSQL settings")
    url = sa.URL.create(
        "postgresql+psycopg",
        host=config.host,
        port=config.port,
        username=config.user,
        password=config.password.get_secret_value(),
        database=config.database,
        query={
            "sslmode": "verify-full",
            "sslrootcert": config.ca,
            "gssencmode": "disable",
            "connect_timeout": "8",
            "options": "-c search_path=pg_catalog,public",
        },
    )
    engine = sa.create_engine(url, hide_parameters=True, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            if not conn.scalar(sa.text("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()")):
                raise ValueError("Encrypted connection required")
            if (
                conn.scalar(
                    sa.text("""
              SELECT rolsuper OR rolcreatedb OR rolcreaterole OR
                has_schema_privilege('public','CREATE') OR
                has_table_privilege('public.publications','DELETE,TRUNCATE') OR
                has_table_privilege('public.alembic_version','DELETE,TRUNCATE') OR
                has_any_column_privilege('public.alembic_version','INSERT,UPDATE') OR
                EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema='public'
                    AND table_name IN ('episodes','publications','transcripts','summaries')
                    AND NOT (table_name='episodes' AND column_name IN ('title','show'))
                    AND NOT (table_name='publications'
                             AND column_name IN ('manifest','objects','projection'))
                    AND has_column_privilege('public.'||table_name,column_name,'UPDATE')
                ) OR EXISTS (
                    SELECT 1 FROM unnest(ARRAY['episodes','transcripts','summaries']) AS t
                    WHERE has_table_privilege('public.'||t,'DELETE,TRUNCATE')
                )
              FROM pg_roles WHERE rolname=current_user
            """)
                )
                is not False
            ):
                raise ValueError("Use a restricted service role")
            if (
                conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
                != "0002_publications"
            ):
                raise ValueError("Unexpected catalog version")
        return engine
    except Exception:
        engine.dispose()
        raise


def application(config: Settings, engine: sa.Engine) -> FastAPI:
    reader = Path(config.reader)
    with engine.connect() as conn:
        check_withdrawals(conn)
    grants = {
        key: Grant(UUID(item.owner), item.role, item.expires) for key, item in config.grants.items()
    }
    return create_app(engine, Objects(Path(config.objects)), config.origin, grants, reader)


def check_withdrawals(conn: sa.Connection) -> None:
    if conn.scalar(
        sa.text("""
        SELECT EXISTS (
            SELECT 1 FROM publications p WHERE
              (p.manifest IS NULL AND (p.objects IS NOT NULL OR p.projection IS NOT NULL))
              OR (p.manifest IS NOT NULL AND (p.withdrawal OR EXISTS (
                  SELECT 1 FROM publications w WHERE w.owner_id=p.owner_id
                  AND w.episode_id=p.episode_id AND w.withdrawal AND w.position>p.position
              )))
        )
    """)
    ):
        raise ValueError("Inconsistent withdrawal history")


def audit(engine: sa.Engine, objects: Objects, *, rebuild: bool = False) -> tuple[int, int]:
    """Check all live versions in isolation. Roll back all repairs on any failure."""
    total = repairs = 0
    with engine.begin() as conn:
        conn.execute(sa.text("SELECT pg_advisory_xact_lock(7280402)"))
        check_withdrawals(conn)
        rows = conn.execute(
            sa.select(publications)
            .where(publications.c.manifest.is_not(None))
            .execution_options(yield_per=1)
        )
        for row in rows:
            if row.withdrawal:
                raise ValueError("Invalid withdrawal")
            _, _, saved = checked_files(row, objects)
            projection = saved.model_dump() if saved else None
            if row.projection != projection:
                if not rebuild:
                    raise ValueError("Projection mismatch")
                conn.execute(
                    publications.update()
                    .where(publications.c.position == row.position)
                    .values(projection=projection if projection else sa.null())
                )
                repairs += 1
            total += 1
    return total, repairs


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true")
    mode.add_argument("--rebuild-projections", action="store_true")
    args = parser.parse_args()
    try:
        config = settings(args.config)
        engine = connect(config)
        try:
            if args.audit or args.rebuild_projections:
                total, repairs = audit(
                    engine, Objects(Path(config.objects)), rebuild=args.rebuild_projections
                )
                print(f"Verified {total} versions and rebuilt {repairs} projections")
                return
            app = application(config, engine)
            uvicorn.run(
                app,
                host="127.0.0.1",
                port=8080,
                access_log=False,
                proxy_headers=False,
                log_level="critical",
            )
        finally:
            engine.dispose()
    except (ValueError, OSError, SQLAlchemyError):
        raise SystemExit(
            "Private service unavailable. Check configuration and catalog access"
        ) from None


if __name__ == "__main__":
    main()
