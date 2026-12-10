"""Local browser upload acceptance: only complete bounded bytes become a workspace."""

import hashlib
import io
import json
import socket
import threading
import wave
from collections.abc import Callable, Iterator
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from urllib.parse import quote

import pytest
from typer.testing import CliRunner

import autopodcast.preview_import as preview_import
import autopodcast.preview_server as preview_server
from autopodcast.cli import app
from autopodcast.episodes.episode import EpisodeError, _stage_workspace
from autopodcast.preview_import import MAX_IMPORT_BYTES
from autopodcast.preview_server import PreviewServer
from autopodcast.storage.artifacts import rename_new_directory


@pytest.fixture
def inbox(tmp_path: Path) -> Iterator[tuple[PreviewServer, Path]]:
    root = tmp_path / "imports"
    root.mkdir(mode=0o700)
    with PreviewServer([], 0, import_dir=root) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server, root
        finally:
            server.shutdown()
            worker.join(timeout=3)
            assert not worker.is_alive()


def _wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x81" * 8000)
    return buffer.getvalue()


def _request(
    server: PreviewServer,
    method: str,
    route: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    truncated: bool = False,
) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        conn.request(method, server.prefix + route, body=body, headers=headers or {})
        if truncated:
            assert conn.sock is not None
            conn.sock.shutdown(socket.SHUT_WR)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _headers(server: PreviewServer) -> dict[str, str]:
    return {
        "Origin": f"http://{server.authority}",
        "Content-Type": "application/octet-stream",
        "X-AutoPodcast-Import": "1",
    }


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_import_creates_resumable_workspace_and_deduplicates(
    inbox: tuple[PreviewServer, Path],
) -> None:
    server, root = inbox
    assert _request(server, "GET", "episodes.json") == (200, b"[]")
    status, config = _request(server, "GET", "import.json")
    assert status == 200 and json.loads(config) == {"enabled": True, "max_bytes": MAX_IMPORT_BYTES}
    audio = _wav()
    digest = hashlib.sha256(audio).hexdigest()
    headers = _headers(server) | {"X-AutoPodcast-Title": quote("合成測試 / ../", safe="")}
    status, receipt = _request(server, "POST", "import", body=audio, headers=headers)
    assert status == 201 and json.loads(receipt) == {
        "workspace": f"import-{digest}",
        "state": "transcription_pending",
        "inbox_moved": False,
    }
    [workspace] = root.iterdir()
    assert workspace.name == f"import-{digest}" and workspace.stat().st_mode & 0o077 == 0
    assert (workspace / "audio" / digest).read_bytes() == audio
    assert not (workspace / "transcription").exists() and not (workspace / "summary-tasks").exists()
    report = CliRunner().invoke(app, ["episode", "status", str(workspace)])
    assert report.exit_code == 0
    value = json.loads(report.stdout)
    assert value["title"] == "合成測試 / ../" and value["audio_sha256"] == digest
    assert value["state"] == "transcription_pending" and value["model"] == "x-asr"
    assert _request(server, "POST", "import", body=audio, headers=headers)[0] == 409
    assert list(root.iterdir()) == [workspace]
    assert _request(server, "GET", "episodes.json") == (200, b"[]")
    assert _request(server, "GET", "episode/0/audio")[0] == 404


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_import_rejects_untrusted_requests_and_partial_uploads(
    inbox: tuple[PreviewServer, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, root = inbox
    audio = _wav()
    headers = _headers(server)
    for changed, expected in (
        ({"Host": "example.test"}, 404),
        ({"Origin": "https://example.test"}, 403),
        ({"X-AutoPodcast-Import": ""}, 403),
        ({"Content-Type": "multipart/form-data"}, 415),
        ({"Transfer-Encoding": "chunked"}, 415),
        ({"Content-Length": str(MAX_IMPORT_BYTES + 1)}, 413),
        ({"Content-Length": "+12"}, 400),
        ({"X-AutoPodcast-Title": "%0Aforged"}, 400),
    ):
        assert (
            _request(server, "POST", "import", body=audio, headers=headers | changed)[0] == expected
        )
    assert _request(server, "OPTIONS", "import", headers=headers)[0] == 501
    assert _request(server, "POST", "../import", body=audio, headers=headers)[0] == 501
    assert _request(server, "POST", "import", body=b"not audio", headers=headers)[0] == 415
    assert (
        _request(
            server,
            "POST",
            "import",
            body=audio,
            headers=headers | {"Content-Length": str(len(audio) + 1)},
            truncated=True,
        )[0]
        == 400
    )
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        conn.request("POST", "/wrong-capability/import", body=audio, headers=headers)
        assert conn.getresponse().status == 404
    finally:
        conn.close()
    monkeypatch.setattr(preview_server, "IMPORT_READ_SECONDS", 0.4)
    conn = _partial(server, audio)
    try:
        _wait(lambda: bool(list(root.glob(".upload-*"))))
        assert conn.getresponse().status == 408
    finally:
        conn.close()
    assert not list(root.iterdir())


def _partial(server: PreviewServer, audio: bytes) -> HTTPConnection:
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    conn.request(
        "POST",
        server.prefix + "import",
        body=audio[:64],
        headers=_headers(server) | {"Content-Length": str(len(audio))},
    )
    return conn


def _wait(ready: Callable[[], bool]) -> None:
    deadline = monotonic() + 2
    while not ready():
        assert monotonic() < deadline, "Upload did not reach expected state"
        sleep(0.005)


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_root_move_during_body_receipt_cleans_anchored_staging(
    inbox: tuple[PreviewServer, Path],
) -> None:
    server, root = inbox
    audio = _wav()
    parked = root.with_name("parked")
    conn = _partial(server, audio)
    try:
        _wait(lambda: bool(list(root.glob(".upload-*"))))
        root.rename(parked)
        root.mkdir(mode=0o700)
        conn.send(audio[64:])
        assert conn.getresponse().status == 409
    finally:
        conn.close()
    assert not list(root.iterdir()) and not list(parked.iterdir())


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_close_interrupts_stalled_upload_and_cleans_spool(
    inbox: tuple[PreviewServer, Path],
) -> None:
    server, root = inbox
    conn = _partial(server, _wav())
    try:
        _wait(lambda: bool(list(root.glob(".upload-*"))))
        server.shutdown()
        server.server_close()
        assert conn.getresponse().status == 400
        assert not list(root.iterdir())
    finally:
        conn.close()


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_close_waits_for_workspace_publication(
    inbox: tuple[PreviewServer, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, root = inbox
    entered, release = threading.Event(), threading.Event()

    def slowed(*args: Any, **kwargs: Any) -> None:
        entered.set()
        assert release.wait(3)
        _stage_workspace(*args, **kwargs)

    monkeypatch.setattr(preview_import, "_stage_workspace", slowed)
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
    closer = threading.Thread(target=server.server_close, daemon=True)
    try:
        try:
            conn.request("POST", server.prefix + "import", body=_wav(), headers=_headers(server))
            assert entered.wait(3)
            server.shutdown()
            closer.start()
            _wait(lambda: server._closing_imports)
            assert closer.is_alive()
            assert not list(root.glob("import-*"))
        finally:
            release.set()
            if closer.ident is not None:
                closer.join(timeout=3)
        assert conn.getresponse().status == 201
    finally:
        conn.close()
    assert not closer.is_alive()
    [workspace] = root.iterdir()
    assert (workspace / "episode.json").is_file()


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_final_rename_cannot_publish_into_a_replacement(
    inbox: tuple[PreviewServer, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, root = inbox
    parked = root.with_name("original-inbox")

    def replace_at_publication(source: Path, destination: Path) -> None:
        root.rename(parked)
        root.mkdir(mode=0o700)
        rename_new_directory(source, destination)

    monkeypatch.setattr(preview_import, "rename_new_directory", replace_at_publication)
    status, receipt = _request(server, "POST", "import", body=_wav(), headers=_headers(server))
    assert status == 201
    assert not list(root.iterdir())
    [workspace] = parked.iterdir()
    assert json.loads(receipt) == {
        "workspace": workspace.name,
        "state": "transcription_pending",
        "inbox_moved": True,
    }
    assert (workspace / "episode.json").is_file()


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_import_rejects_a_replaced_destination(inbox: tuple[PreviewServer, Path]) -> None:
    server, root = inbox
    old = root.with_name("old-inbox")
    root.rename(old)
    root.mkdir(mode=0o700)
    assert _request(server, "POST", "import", body=_wav(), headers=_headers(server))[0] == 409
    assert not list(root.iterdir()) and not list(old.iterdir())


def test_import_directory_must_be_private(tmp_path: Path) -> None:
    root = tmp_path / "not-private"
    root.mkdir(mode=0o755)
    with pytest.raises(EpisodeError, match="private and owned"):
        PreviewServer([], 0, import_dir=root)
    root.chmod(0o700)
    symlink = tmp_path / "linked"
    symlink.symlink_to(root, target_is_directory=True)
    with pytest.raises(EpisodeError, match="non-symlink"):
        PreviewServer([], 0, import_dir=symlink)
    assert not list(root.iterdir())
