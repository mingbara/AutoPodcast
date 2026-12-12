"""Exercise C1 against a fresh, socket-only PostgreSQL cluster."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from autopodcast.storage.catalog import episodes, summaries, transcripts

pytestmark = pytest.mark.services
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
OWNER, OTHER, EPISODE, SECOND, REV, NEXT = (UUID(int=i) for i in range(1, 7))
KEY = {"owner_id": OWNER, "episode_id": EPISODE}
VERSION = dict(revision_id=REV, sha256="a" * 64, size_bytes=42, schema_version="1.0")


def config(connection: sa.Connection) -> Config:
    result = Config(attributes={"connection": connection})
    result.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    return result


@pytest.fixture(scope="module")
def postgres() -> Iterator[sa.Engine]:
    # Never inherit a service file, host address or credentials from the operator.
    with pytest.MonkeyPatch.context() as patch, TemporaryDirectory(dir="/tmp") as private:
        for name in list(os.environ):
            if name.startswith("PG"):
                patch.delenv(name)
        data = Path(private) / "cluster"
        subprocess.run(
            [
                "initdb",
                "-D",
                data,
                "-U",
                "fixture",
                "--auth-local=trust",
                "--auth-host=reject",
                "--no-locale",
                "--encoding=UTF8",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with (data / "postgresql.conf").open("a") as settings:
            settings.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{private}'\n")
        ctl = ["pg_ctl", "-D", str(data), "-w", "-t", "30"]
        subprocess.run([*ctl, "-l", str(data / "postgres.log"), "start"], check=True)
        try:
            url = sa.URL.create(
                "postgresql+psycopg",
                username="fixture",
                database="postgres",
                query={"host": private},
            )
            engine = sa.create_engine(url, poolclass=sa.NullPool)
            try:
                with engine.begin() as conn:
                    assert conn.scalar(sa.text("SHOW data_directory")) == str(data)
                    assert conn.scalar(sa.text("SHOW listen_addresses")) == ""
                    command.upgrade(config(conn), "head")
                yield engine
            finally:
                engine.dispose()
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


@pytest.fixture
def db(postgres: sa.Engine) -> Iterator[sa.Connection]:
    with postgres.connect() as connection:
        connection.begin()
        connection.execute(
            episodes.insert(), [KEY, {**KEY, "owner_id": OTHER}, {**KEY, "episode_id": SECOND}]
        )
        yield connection
        # Closing the connection rolls back this test's transaction.


def test_migration_round_trip(postgres: sa.Engine) -> None:
    with postgres.begin() as conn:
        cfg = config(conn)
        command.upgrade(cfg, "head")
        command.check(cfg)
        assert (
            conn.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0002_publications"
        )
        command.downgrade(cfg, "0001_catalog")
        conn.execute(episodes.insert().values(**KEY))
        command.upgrade(cfg, "head")
        assert conn.scalar(sa.select(episodes.c.episode_id)) == EPISODE
        conn.execute(episodes.delete())
        command.downgrade(cfg, "base")
        assert sa.inspect(conn).get_table_names() == ["alembic_version"]
        command.upgrade(cfg, "head")
        command.check(cfg)


def test_populated_downgrade_refused(db: sa.Connection) -> None:
    with pytest.raises(RuntimeError, match="populated catalog"):
        command.downgrade(config(db), "base")
    assert db.scalar(sa.select(sa.func.count()).select_from(episodes)) == 3


def test_summary_only_needs_no_transcript(db: sa.Connection) -> None:
    db.execute(summaries.insert().values(**KEY, **VERSION))
    db.execute(episodes.update().filter_by(**KEY).values(title="New title"))
    assert db.scalar(sa.select(episodes.c.title).filter_by(**KEY)) == "New title"
    assert db.scalar(sa.select(sa.func.count()).select_from(transcripts)) == 0


@pytest.mark.parametrize(
    ("table", "change"),
    [
        (transcripts, {"sha256": "b" * 64}),
        (summaries, {"sha256": "b" * 64}),
        (summaries, {"transcript_revision_id": NEXT}),
    ],
)
def test_revisions_reject_in_place_edits(
    db: sa.Connection, table: sa.Table, change: dict[str, object]
) -> None:
    db.execute(transcripts.insert().values(**KEY, **VERSION))
    db.execute(transcripts.insert().values({**KEY, **VERSION, "revision_id": NEXT}))
    db.execute(summaries.insert().values(**KEY, **VERSION, transcript_revision_id=REV))
    with pytest.raises(IntegrityError, match="Catalog revisions are immutable"):
        db.execute(table.update().filter_by(**KEY, revision_id=REV).values(change))


def test_revision_scope_and_optional_source(db: sa.Connection) -> None:
    db.execute(transcripts.insert().values(**KEY, **VERSION))
    db.execute(transcripts.insert().values(**KEY, **{**VERSION, "revision_id": NEXT}))
    db.execute(summaries.insert().values(**KEY, **VERSION, transcript_revision_id=REV))
    db.execute(summaries.insert().values(**KEY, **{**VERSION, "revision_id": NEXT}))
    for key in ({**KEY, "owner_id": OTHER}, {**KEY, "episode_id": SECOND}):
        db.execute(transcripts.insert().values(**key, **VERSION))
        db.execute(summaries.insert().values(**key, **VERSION, transcript_revision_id=REV))
    rows = db.execute(
        sa.select(summaries.c.revision_id, summaries.c.transcript_revision_id).filter_by(**KEY)
    ).all()
    assert set(rows) == {(REV, REV), (NEXT, None)}


@pytest.mark.parametrize("key", [{**KEY, "owner_id": OTHER}, {**KEY, "episode_id": SECOND}, KEY])
def test_reject_wrong_source(db: sa.Connection, key: dict[str, UUID]) -> None:
    db.execute(transcripts.insert().values(**KEY, **VERSION))
    source = NEXT if key == KEY else REV
    with pytest.raises(IntegrityError, match="summaries_source"):
        db.execute(summaries.insert().values(**key, **VERSION, transcript_revision_id=source))


@pytest.mark.parametrize("table", [transcripts, summaries])
def test_orphan_rejected_even_without_source(db: sa.Connection, table: sa.Table) -> None:
    with pytest.raises(IntegrityError):
        db.execute(table.insert().values(owner_id=OTHER, episode_id=SECOND, **VERSION))


@pytest.mark.parametrize("table", [transcripts, summaries])
def test_duplicate_revision_rolls_back_batch(postgres: sa.Engine, table: sa.Table) -> None:
    with pytest.raises(IntegrityError, match=f"{table.name}_pkey"), postgres.begin() as conn:
        conn.execute(episodes.insert().values(**KEY))
        for _ in range(2):
            conn.execute(table.insert().values(**KEY, **VERSION))
    with postgres.connect() as conn:
        assert conn.scalar(sa.select(episodes.c.owner_id)) is None
        assert conn.scalar(sa.select(table.c.revision_id)) is None


@pytest.mark.parametrize("table", [transcripts, summaries])
@pytest.mark.parametrize(
    "invalid", [{"sha256": "g" * 64}, {"size_bytes": 0}, {"schema_version": " "}]
)
def test_invalid_metadata(db: sa.Connection, table: sa.Table, invalid: dict[str, object]) -> None:
    with pytest.raises(IntegrityError):
        db.execute(table.insert().values({**KEY, **VERSION, **invalid}))


def test_private_publish_retry_and_withdrawal(
    postgres: sa.Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import secrets
    import time

    from fastapi.testclient import TestClient
    from test_local_preview import demo_workspace

    from autopodcast.episodes.episode import EpisodeError
    from autopodcast.episodes.publication import PublicationScope
    from autopodcast.episodes.publication_state import canonical, change, digest, find, prepare
    from autopodcast.episodes.sync import sync
    from autopodcast.storage.api import Grant, create_app
    from autopodcast.storage.catalog import publications
    from autopodcast.storage.library import Objects, collect

    inbox, store, bucket = [tmp_path / name for name in ("inbox", "state", "bucket")]
    for directory in (inbox, store, bucket):
        directory.mkdir(mode=0o700)
    objects = Objects(bucket)
    origin = "https://library.invalid"
    workspace = demo_workspace(inbox, "Episode")
    record = prepare(store, workspace, PublicationScope.BOTH, origin, OWNER.hex, register=True)
    episode = record.current.episode
    confirmation = digest(canonical(record.current))
    publisher, reader, other = [secrets.token_urlsafe(32) for _ in range(3)]
    expiry = int(time.time()) + 300
    client = TestClient(
        create_app(
            postgres,
            objects,
            origin,
            {
                digest(publisher.encode()): Grant(OWNER, "publisher", expiry),
                digest(reader.encode()): Grant(OWNER, "reader", expiry),
                digest(other.encode()): Grant(OTHER, "publisher", expiry),
            },
        )
    )
    calls: list[bytes | None] = []
    headers = {"Authorization": "Bearer " + publisher}

    def transport(destination: str, path: str, body: bytes | None) -> bytes | None:
        assert destination == origin
        calls.append(body)
        response = client.request("POST" if body else "GET", path, headers=headers, content=body)
        assert response.status_code == 200, response.text
        if len(calls) == 1:
            raise OSError("lost acknowledgement")
        return bytes(response.content)

    with pytest.raises(EpisodeError):
        sync(store, episode, origin, workspace, transport)
    change(store, episode, "approve", confirmation, workspace)
    with pytest.raises(EpisodeError):
        sync(store, episode, "https://different.invalid", workspace, transport)
    assert not calls
    with pytest.raises(OSError):
        sync(store, episode, origin, workspace, transport)
    assert find(store, episode).state == "unknown"
    assert sync(store, episode, origin, None, transport).state == "published"
    body = calls[0]
    assert body and calls[1] is None
    url = "/v1/publish"
    assert client.post(url, content=body).status_code == 401
    for token in (other, reader):
        assert (
            client.post(url, content=body, headers={"authorization": "Bearer " + token}).status_code
            == 403
        )
    assert client.post(url, headers=headers, content=body).status_code == 200
    assert len(list(bucket.iterdir())) == 2
    assert client.get("/objects/" + next(bucket.iterdir()).name, headers=headers).status_code == 404
    upload = json.loads(body)
    upload["manifest"]["labels"]["title"] = "Changed"
    assert client.post(url, headers=headers, json=upload).status_code == 409
    upload["manifest"]["publication"] = "b" * 32
    assert client.post(url, headers=headers, json=upload).status_code == 409
    upload["manifest"]["previous"] = record.current.publication
    bad = json.loads(json.dumps(upload))
    bad["files"]["transcript"] = "AA=="
    assert client.post(url, headers=headers, json=bad).status_code == 409

    def broken(raw: bytes) -> str:
        raise OSError("storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(objects, "put", broken)
        assert client.post(url, headers=headers, json=upload).status_code == 503
    upload["manifest"]["transcript"]["id"] = "c" * 32
    upload["manifest"]["source"] = "c" * 32

    def rollback(*args: object, **kwargs: object) -> None:
        raise sa.exc.SQLAlchemyError("transaction failed")

    with monkeypatch.context() as patch:
        patch.setattr("autopodcast.storage.library._revision", rollback)
        assert client.post(url, headers=headers, json=upload).status_code == 503
    assert collect(postgres, objects) == 2
    assert client.post(url, headers=headers, json=upload).status_code == 409
    assert collect(postgres, objects) == 2
    with postgres.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(publications)) == 1
    change(store, episode, "withdraw", confirmation)
    assert sync(store, episode, origin, None, transport).state == "withdrawn"
    assert client.post(url, headers=headers, content=body).status_code == 409
    assert collect(postgres, objects) == 2 and not list(bucket.iterdir())
    with postgres.connect() as conn:
        assert (
            conn.scalar(
                sa.select(publications.c.projection).where(publications.c.withdrawal.is_(False))
            )
            is None
        )
    tombstone = find(store, episode).acknowledged
    upload["manifest"]["publication"] = record.current.publication
    upload["manifest"]["previous"] = tombstone
    assert client.post(url, headers=headers, json=upload).status_code == 409
    assert not list(bucket.iterdir())
    single = prepare(store, workspace, PublicationScope.SUMMARY, origin, OWNER.hex)
    assert single.current.summary != record.current.summary
    change(store, episode, "approve", digest(canonical(single.current)), workspace)
    assert sync(store, episode, origin, workspace, transport).state == "published"
    combined = prepare(store, workspace, PublicationScope.BOTH, origin, OWNER.hex)
    assert combined.current.summary == record.current.summary
    change(store, episode, "approve", digest(canonical(combined.current)), workspace)
    assert sync(store, episode, origin, workspace, transport).state == "published"
