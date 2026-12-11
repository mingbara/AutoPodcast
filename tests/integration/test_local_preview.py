"""Localhost HTTP acceptance using a generated, playable workspace."""

import hashlib
import io
import json
import os
import subprocess
import threading
import wave
from http.client import HTTPConnection
from pathlib import Path

import pytest

from autopodcast.episodes.episode import advance_episode, create_workspace
from autopodcast.preview_server import PreviewServer, _media_type, _range
from autopodcast.speech.asr import ASRSegment
from autopodcast.summaries.map_reduce import map_import, reduce_import, reduce_prepare


class DemoASR:
    model_id = "synthetic-preview"
    checkpoint_key = "synthetic-preview-v1"
    count = 0

    def transcribe(self, pcm: bytes) -> list[ASRSegment]:
        lines = [
            "我們從一杯咖啡開始：先聞香氣，再慢慢找出烘焙帶來的風味。",
            "把喝到的酸甜、香氣和餘韻寫成筆記，下次就能比較不同的沖煮方式。",
        ]
        text = lines[self.count]
        self.count += 1
        return [ASRSegment(0, len(pcm) // 32, text)]


def demo_workspace(root: Path, title: str, *, mp3: bool = False) -> Path:
    audio = root / "source.wav"
    with wave.open(str(audio), "wb") as writer:
        writer.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        writer.writeframes(bytes(range(120, 136)) * 11_000)
    if mp3:
        encoded = root / "source.mp3"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", str(audio), str(encoded)], check=True
        )
        audio = encoded
    workspace = create_workspace(
        audio, root / "workspace", "x-asr", "zh-TW", title=title, show="週末慢聽"
    )
    result = advance_episode(workspace, lambda _: DemoASR(), prepare_next=True)
    plan = result["summary"]
    assert isinstance(plan, dict)
    package = Path(plan["package"])
    manifest = json.loads((package / "manifest.json").read_bytes())
    summary = {
        k: manifest[k]
        for k in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
    }
    points = [
        {
            "text": "用香氣、酸甜和餘韻三個面向建立自己的咖啡風味筆記。",
            "segment_ids": ["segment-2"],
        },
        {"text": "先聞香再入口，給自己一點時間辨認喜歡的風味。", "segment_ids": ["segment-1"]},
    ]
    for field in ("tldr", "executive_summary", "detailed_summary", "key_points"):
        summary[field] = points
    for field in (
        "chapters",
        "concepts",
        "claims",
        "quotes",
        "references",
        "critical_analysis",
        "actionable_insights",
        "open_questions",
    ):
        summary[field] = []
    summary["coverage"] = {"status": "complete", "chunk_ids": ["c001"]}
    response = root / "response.json"
    response.write_text(json.dumps(summary))
    source = workspace / "transcription" / "transcript.json"
    task = manifest["task_id"]
    map_import(task, source, workspace, "c001", response)
    reduce_prepare(task, source, workspace)
    reduce_import(task, source, workspace, response)
    return workspace


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_preview_reads_only_selected_episodes_and_supports_audio_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = demo_workspace(tmp_path, "<script>local title</script>")
    with PreviewServer([workspace], 0) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        def get(
            path: str, headers: dict[str, str] | None = None, method: str = "GET"
        ) -> tuple[int, dict[str, str], bytes]:
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request(method, path, headers=headers or {})
                result = conn.getresponse()
                return result.status, dict(result.getheaders()), result.read()
            finally:
                conn.close()

        try:
            assert get("/")[0] == 404
            assert get(server.prefix, {"Host": "example.com"})[0] == 404
            assert get(server.prefix + "../episode/0/audio")[0] == 404
            assert get(server.prefix + "episode/1/data")[0] == 404
            assert get(server.prefix + "episode/0/data", method="POST")[0] == 501
            assert get(server.prefix + "import", method="POST")[0] == 404
            assert json.loads(get(server.prefix + "import.json")[2]) == {
                "enabled": False,
                "max_bytes": None,
            }
            status, headers, page = get(server.prefix)
            assert status == 200 and b'<script type="module" src="app.js">' in page
            assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
            assert headers["Cache-Control"] == "no-store"
            assets = (
                ("style.css", "text/css"),
                *(
                    (name, "text/javascript")
                    for name in (
                        "app.js",
                        "player.js",
                        "summary.js",
                        "transcript.js",
                        "upload.js",
                        "view.js",
                    )
                ),
            )
            for asset, kind in assets:
                status, headers, body = get(server.prefix + asset)
                assert status == 200 and body and headers["Content-Type"].startswith(kind)
                assert headers["X-Content-Type-Options"] == "nosniff"
            assert get(server.prefix + "unknown.js")[0] == 404
            assert get(server.prefix + "../player.js")[0] == 404
            assert json.loads(get(server.prefix + "episodes.json")[2]) == [
                {"id": 0, "title": "<script>local title</script>", "show": "週末慢聽"}
            ]
            data_route = server.prefix + "episode/0/data"
            payload = json.loads(get(data_route)[2])
            assert payload["sections"][0]["entries"][0]["segment_ids"] == ["segment-2"]
            assert str(workspace) not in json.dumps(payload)
            audio_route = server.prefix + "episode/0/audio"
            status, headers, excerpt = get(audio_route, {"Range": "bytes=0-11"})
            assert status == 206 and excerpt[:4] == b"RIFF" and excerpt[8:12] == b"WAVE"
            size = payload["audio"]["size_bytes"]
            assert headers["Content-Range"] == f"bytes 0-11/{size}"
            assert headers["Content-Type"] == "audio/wav"
            assert (
                get(audio_route, {"Range": "bytes=-5"})[2]
                == (tmp_path / "source.wav").read_bytes()[-5:]
            )
            assert get(audio_route, {"Range": f"bytes={size}-"})[0] == 416
            _, headers, head = get(audio_route, method="HEAD")
            assert not head and headers["Content-Length"] == str(size)
            stored = workspace / "audio" / payload["audio"]["sha256"]
            stored.write_bytes(b"broken")
            assert get(audio_route)[0] == get(data_route)[0] == 409
            parked = tmp_path / "original"
            workspace.rename(parked)
            replacement = tmp_path / "replacement"
            replacement.mkdir()
            # Even a replacement with identical audio has not been selected.
            swapped = demo_workspace(replacement, "Unselected episode")
            swapped.rename(workspace)
            assert get(audio_route)[0] == get(data_route)[0] == 409
            workspace.rename(swapped)
            parked.rename(workspace)
            original_open = os.open
            seen_swap = threading.Event()

            def swap_during_open(
                path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
                flags: int,
                mode: int = 0o777,
                *,
                dir_fd: int | None = None,
            ) -> int:
                if path != workspace:
                    return original_open(path, flags, mode, dir_fd=dir_fd)
                workspace.rename(parked)
                swapped.rename(workspace)
                try:
                    seen_swap.set()
                    return original_open(path, flags, mode, dir_fd=dir_fd)
                finally:
                    workspace.rename(swapped)
                    parked.rename(workspace)

            with monkeypatch.context() as context:
                context.setattr(os, "open", swap_during_open)
                assert get(data_route)[0] == 409 and seen_swap.is_set()
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_import_playback_requires_a_validated_summary(tmp_path: Path) -> None:
    source_root = tmp_path / "demo"
    source_root.mkdir()
    workspace = demo_workspace(source_root, "Saved import")
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    digest = hashlib.sha256((source_root / "source.wav").read_bytes()).hexdigest()
    name = f"import-{digest}"
    imported = workspace.rename(inbox / name)
    validated = next(imported.glob("summary-tasks/*/validated.json"))
    with PreviewServer([], 0, import_dir=inbox) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()

        def code(endpoint: str) -> int:
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("GET", f"{server.prefix}imports/{name}/{endpoint}")
                response = conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        try:
            assert code("data") == code("audio") == 200
            validated.rename(validated.with_name("held.json"))
            assert code("data") == code("audio") == 409
        finally:
            server.shutdown()
            worker.join(timeout=5)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("bytes=1-", (1, 9)),
        ("bytes=7-70", (7, 9)),
        ("bytes=0-2,5-6", None),
        ("bytes=-0", None),
        ("bytes=4-2", None),
    ],
)
def test_preview_range_bounds(value: str, expected: tuple[int, int] | None) -> None:
    assert _range(value, 10) == expected


def test_mp3_signature_rejects_adts_and_id3_without_a_frame() -> None:
    assert _media_type(io.BytesIO(b"\xff\xfb\x90\x00")) == "audio/mpeg"
    assert _media_type(io.BytesIO(b"\xff\xf1\x50\x80")) is None
    assert _media_type(io.BytesIO(b"ID3\x04\x00\x00\x00\x00\x00\x00")) is None
