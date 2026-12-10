"""Local preview jobs: real FFmpeg, synthetic media, injected recognition only."""

import hashlib
import json
import threading
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import pytest

import autopodcast.preview_import as preview_import
from autopodcast.episodes.episode import (
    BackendFactory,
    EpisodeIdentity,
    _WorkspaceBusy,
    create_workspace,
)
from autopodcast.preview_server import PreviewServer
from autopodcast.speech.asr import ASRSegment


def _imported(root: Path, seconds: int = 21) -> tuple[str, Path]:
    source = root.parent / "synthetic.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x81" * (16_000 * seconds))
    name = "import-" + hashlib.sha256(source.read_bytes()).hexdigest()
    workspace = create_workspace(source, root / name, "x-asr", "zh-TW", title="Local <script>")
    return name, workspace


@contextmanager
def _serve(root: Path, backend: BackendFactory | None) -> Iterator[PreviewServer]:
    with PreviewServer([], 0, import_dir=root, backend=backend) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(timeout=3)
            assert not worker.is_alive()


def _request(
    server: PreviewServer,
    route: str,
    *,
    method: str = "GET",
    origin: str | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        headers = {"Origin": origin or f"http://{server.authority}", "X-AutoPodcast-Import": "1"}
        conn.request(method, server.prefix + route, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def _catalog(server: PreviewServer) -> dict[str, Any]:
    status, _, body = _request(server, "imports.json")
    assert status == 200
    value: dict[str, Any] = json.loads(body)
    return value


def _wait(server: PreviewServer, expected: str) -> None:
    deadline = monotonic() + 5
    while _catalog(server)["items"][0]["state"] != expected:
        assert monotonic() < deadline, "Job did not reach expected state"
        sleep(0.02)


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_existing_import_can_transcribe_pause_resume_and_download(tmp_path: Path) -> None:
    root = tmp_path / "inbox"
    root.mkdir(mode=0o700)
    name, workspace = _imported(root)
    route = f"imports/{name}/"
    entered, release = threading.Event(), threading.Event()

    class Fake:
        model_id = "synthetic-preview"
        checkpoint_key = "synthetic-preview-v1"
        calls = 0

        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            self.calls += 1
            if self.calls == 1:
                entered.set()
                assert release.wait(5)
            return [ASRSegment(0, len(pcm) // 32, "測試逐字稿 <script>")]

    fake = Fake()
    with _serve(root, lambda _: fake) as server:
        catalog = _catalog(server)
        assert catalog["can_transcribe"] and catalog["items"][0]["state"] == "pending"
        assert str(root) not in json.dumps(catalog)
        assert (
            _request(server, route + "start", method="POST", origin="http://other.test")[0] == 403
        )
        assert _request(server, route + "start", method="POST", body=b"arguments")[0] == 400
        assert _request(server, route + "start", method="POST")[0] == 202
        try:
            assert entered.wait(5)
            _wait(server, "running")
            assert _request(server, route + "start", method="POST")[0] == 409
            assert _request(server, route + "pause", method="POST")[0] == 202
            _wait(server, "stopping")
        finally:
            release.set()
        _wait(server, "paused")
        assert not (workspace / "transcription").exists()
        assert len(list((workspace / "checkpoint-windows").glob("*.json"))) == 1
    # Reopen the inbox without relying on process memory or a second upload.
    with _serve(root, lambda _: fake) as server:
        _wait(server, "paused")
        assert _request(server, route + "start", method="POST")[0] == 202
        _wait(server, "ready")
        status, headers, data = _request(server, route + "json")
        assert (
            status == 200
            and headers["Content-Disposition"] == 'attachment; filename="transcript.json"'
        )
        segments = json.loads(data)["segments"]
        assert [(row["start_ms"], row["end_ms"]) for row in segments] == [
            (0, 20_000),
            (20_000, 21_000),
        ]
        assert fake.calls == 2
        # SRT rejects angle brackets; VTT can still be retrieved, with literal text escaping.
        assert _request(server, route + "srt")[0] == 404
        assert b"&lt;script&gt;" in _request(server, route + "vtt")[2]
        (workspace / "transcript.vtt").write_text("stale subtitle", encoding="utf-8")
        assert _request(server, route + "vtt")[0] == 409
        assert len(list((workspace / "summary-tasks").glob("*/manifest.json"))) == 1
        assert not list(workspace.rglob("codex-usage"))
        (workspace / "transcription/transcript.json").write_bytes(b"{}")
        damaged = _catalog(server)["items"][0]
        assert damaged["state"] == "damaged" and damaged["downloads"] == []
        assert _request(server, route + "json")[0] == 409


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_upload_only_mode_cannot_start_transcription(tmp_path: Path) -> None:
    root = tmp_path / "inbox"
    root.mkdir(mode=0o700)
    name, workspace = _imported(root, 1)
    with _serve(root, None) as server:
        assert _catalog(server)["can_transcribe"] is False
        assert _request(server, f"imports/{name}/start", method="POST")[0] == 503
        assert not (workspace / "checkpoint.json").exists()
        assert _request(server, "imports/../start", method="POST")[0] == 501


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_exact_selection_is_visible_beyond_catalog_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "inbox"
    root.mkdir(mode=0o700)
    name, _ = _imported(root, 1)
    monkeypatch.setattr(preview_import, "_INBOX_SCAN_LIMIT", 0)
    with _serve(root, None) as server:
        assert _catalog(server)["truncated"] and not _catalog(server)["items"]
        code, _, body = _request(server, f"imports.json?workspace={name}")
        assert code == 200 and json.loads(body)["items"][0]["workspace"] == name


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_transient_worker_lock_conflict_is_retryable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "inbox"
    root.mkdir(mode=0o700)
    name, _ = _imported(root, 1)
    original = preview_import.ImportInbox.open_episode

    @contextmanager
    def temporary_conflict(
        inbox: preview_import.ImportInbox,
        requested: str,
        *,
        shared: bool,
    ) -> Iterator[tuple[Path, EpisodeIdentity]]:
        if not shared:
            raise _WorkspaceBusy("Transient lock")
        with original(inbox, requested, shared=True) as pair:
            yield pair

    def forbidden_backend(_: object) -> Any:
        pytest.fail("An unavailable lock must not start ASR")

    monkeypatch.setattr(preview_import.ImportInbox, "open_episode", temporary_conflict)
    with _serve(root, forbidden_backend) as server:
        assert _request(server, f"imports/{name}/start", method="POST")[0] == 202
        _wait(server, "failed")
        assert not _catalog(server)["active"]


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_workspace_replacement_before_worker_is_not_processed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "inbox"
    root.mkdir(mode=0o700)
    name, workspace = _imported(root, 1)
    original = preview_import.ImportInbox.open_episode
    parked = tmp_path / "parked"

    @contextmanager
    def swap(
        inbox: preview_import.ImportInbox, requested: str, *, shared: bool
    ) -> Iterator[tuple[Path, EpisodeIdentity]]:
        if not shared:
            workspace.rename(parked)
            create_workspace(tmp_path / "synthetic.wav", workspace, "x-asr", "zh-TW")
        with original(inbox, requested, shared=shared) as pair:
            yield pair

    def forbidden_backend(_: object) -> Any:
        pytest.fail("Replacement directory must not be transcribed")

    monkeypatch.setattr(preview_import.ImportInbox, "open_episode", swap)
    with _serve(root, forbidden_backend) as server:
        assert _request(server, f"imports/{name}/start", method="POST")[0] == 202
        _wait(server, "failed")
    assert not (workspace / "checkpoint.json").exists()
    assert not (parked / "checkpoint.json").exists()
