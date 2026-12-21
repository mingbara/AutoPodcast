"""Managed-profile rehearsal on disposable loopback TLS PostgreSQL and copied objects."""

import base64
import json
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from uuid import UUID

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError, ProgrammingError
from test_local_preview import demo_workspace
from test_postgres_catalog import cluster

from autopodcast.episodes.publication import PublicationScope
from autopodcast.episodes.publication_state import checked_files, digest, prepare
from autopodcast.episodes.sync import Upload, Withdrawal
from autopodcast.storage.catalog import publications
from autopodcast.storage.library import Objects, apply
from autopodcast.storage.service import application, audit, connect, settings

pytestmark = pytest.mark.services


def test_restore_with_later_withdrawal(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with cluster(port) as admin:
        base = Path(str(admin.url.query["host"]))
        password = secrets.token_hex(32)
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f"CREATE ROLE podcast_runtime LOGIN PASSWORD '{password}'")
            conn.exec_driver_sql(Path("infrastructure/runtime-grants.sql").read_text())
            conn.exec_driver_sql("CREATE DATABASE restored")
        token = secrets.token_urlsafe(32)
        owner = UUID(int=789)
        origin = "https://private.invalid"
        bucket, journal, inbox, reader = [
            tmp_path / n for n in ("objects", "journal", "inbox", "reader")
        ]
        for directory in (bucket, journal, inbox, reader):
            directory.mkdir(mode=0o700)
        (reader / "assets").mkdir()
        for asset in ("reader.html", "assets/reader.js", "assets/reader.css"):
            (reader / asset).write_text("fixture")
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps(
                {
                    "origin": origin,
                    "host": "localhost",
                    "user": "podcast_runtime",
                    "password": password,
                    "port": port,
                    "database": "postgres",
                    "ca": str(base / "cluster/server.crt"),
                    "objects": str(bucket),
                    "reader": str(reader),
                    "grants": {
                        digest(token.encode()): {
                            "owner": owner.hex,
                            "role": "reader",
                            "expires": int(time.time()) + 120,
                        }
                    },
                }
            )
        )
        path.chmod(0o644)
        with pytest.raises(ValueError, match="Private"):
            settings(path)
        path.chmod(0o600)
        html_asset = reader / "reader.html"
        html_asset.unlink()
        html_asset.hardlink_to(path)
        with pytest.raises(ValueError, match="Separate"):
            settings(path)
        html_asset.unlink()
        html_asset.write_text("fixture")
        cert = base / "cluster/server.crt"
        cert.chmod(0o666)
        with pytest.raises(ValueError, match="trusted"):
            settings(path)
        cert.chmod(0o600)
        config = settings(path)
        with admin.begin() as conn:
            conn.exec_driver_sql("GRANT UPDATE(checksum) ON publications TO podcast_runtime")
        with pytest.raises(ValueError, match="restricted"):
            connect(config)
        with admin.begin() as conn:
            conn.exec_driver_sql("REVOKE UPDATE(checksum) ON publications FROM podcast_runtime")
        with pytest.raises(OperationalError):
            connect(config.model_copy(update={"host": "127.0.0.1"}))
        runtime = connect(config)
        with runtime.connect() as conn, pytest.raises(ProgrammingError):
            conn.execute(sa.text("UPDATE alembic_version SET version_num='bad'"))
        published = []
        for i in range(2):
            workspace = demo_workspace(inbox, f"Published {i}")
            record = prepare(
                journal, workspace, PublicationScope.BOTH, origin, owner.hex, register=True
            )
            files = {
                k: base64.b64encode(v).decode() for k, v in checked_files(record, workspace).items()
            }
            apply(runtime, Objects(bucket), Upload(manifest=record.current, files=files))
            published.append(record.current)
            workspace.rename(inbox / f"saved{i}")
        revoked, retained = published
        archive = tmp_path / "catalog.dump"
        args = ["-h", str(base), "-p", str(port), "-U", "fixture"]
        subprocess.run(["pg_dump", *args, "-Fc", "-f", archive, "postgres"], check=True)
        snapshot = shutil.copytree(bucket, tmp_path / "snapshot")
        manifest = {p.name: digest(p.read_bytes()) for p in snapshot.iterdir()}
        action = Withdrawal(
            operation=secrets.token_hex(16),
            owner=owner.hex,
            episode=revoked.episode,
            previous=revoked.publication,
            pending=revoked.publication,
            destination=origin,
        )
        ack = apply(runtime, Objects(bucket), action)
        runtime.dispose()
        start = time.monotonic()
        subprocess.run(
            [
                "pg_restore",
                *args,
                "--exit-on-error",
                "--single-transaction",
                "-d",
                "restored",
                archive,
            ],
            check=True,
        )
        restored = shutil.copytree(snapshot, tmp_path / "recovered")
        assert {p.name: digest(p.read_bytes()) for p in restored.iterdir()} == manifest
        target = config.model_copy(update={"database": "restored", "objects": str(restored)})
        engine = connect(target)
        try:
            operation = UUID(revoked.publication)
            with engine.connect() as conn:
                old = conn.execute(sa.select(publications).filter_by(operation=operation)).one()
            assert apply(engine, Objects(restored), action) == ack
            with engine.begin() as conn:
                stale = publications.update().filter_by(operation=operation)
                conn.execute(
                    stale.values(
                        manifest=old.manifest, objects=old.objects, projection=old.projection
                    )
                )
            with pytest.raises(ValueError, match="withdrawal"):
                audit(engine, Objects(restored))
            with pytest.raises(ValueError, match="withdrawal"):
                application(target, engine)
            with engine.begin() as conn:
                conn.execute(
                    stale.values(manifest=sa.null(), objects=sa.null(), projection=sa.null())
                )
            with engine.begin() as conn:
                conn.execute(
                    sa.text("UPDATE publications SET projection=NULL WHERE manifest IS NOT NULL")
                )
            with pytest.raises(ValueError, match="Projection"):
                audit(engine, Objects(restored))
            assert audit(engine, Objects(restored), rebuild=True) == (1, 1)
            assert audit(engine, Objects(restored)) == (1, 0)
            client = TestClient(application(target, engine))
            headers = {"authorization": "Bearer " + token}
            base_url = "/v1/library"
            assert client.get(base_url).status_code == 401
            assert client.get(base_url + "/" + revoked.episode, headers=headers).status_code == 404
            items = client.get(base_url, headers=headers).json()["items"]
            assert [item["id"] for item in items] == [retained.episode]
            url = base_url + "/" + retained.episode + "/" + retained.publication
            assert client.get(url, headers=headers).status_code == 200
            elapsed = time.monotonic() - start
            print(
                f"Verified {len(manifest)} objects, "
                f"{sum(p.stat().st_size for p in snapshot.iterdir())} bytes, "
                f"{archive.stat().st_size} dump bytes, {elapsed:.3f} seconds to verified reads"
            )
            for obj in restored.iterdir():
                obj.write_bytes(b"corrupt")
            assert client.get(url, headers=headers).status_code == 503
            with pytest.raises(ValueError):
                audit(engine, Objects(restored), rebuild=True)
        finally:
            engine.dispose()
