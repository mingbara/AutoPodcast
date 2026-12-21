"""Localhost HTTP acceptance using a generated, playable workspace."""

import fcntl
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
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.episodes.episode import advance_episode, create_workspace
from autopodcast.preview_server import PreviewServer, _media_type, _range
from autopodcast.speech.asr import ASRSegment
from autopodcast.summaries.map_reduce import map_import, reduce_import, reduce_prepare
from autopodcast.summaries.summary_tasks import import_revision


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


def test_offline_publication_scopes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = demo_workspace(tmp_path, "Private title")
    task_id = json.loads((workspace / "episode.json").read_bytes())["task_id"]
    transcript = workspace / "transcription/transcript.json"
    original = workspace / "summary-tasks" / task_id / "validated.json"
    response = tmp_path / "response.json"
    draft = json.loads(response.read_bytes())
    draft["tldr"][0]["text"] = "Private edit"
    response.write_text(json.dumps(draft))
    revision, revised, _ = import_revision(task_id, response, transcript, workspace)

    def forbid(*args: object, **kwargs: object) -> None:
        pytest.fail("Publication preview started a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbid)

    def snapshot() -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}

    before = snapshot()
    args = ["episode", "publication-preview", str(workspace), "--scope"]
    runner = CliRunner()
    both = runner.invoke(app, [*args, "both"])
    assert both.exit_code == 0, both.output
    report = json.loads(both.output)
    assert report["authorized"] is False
    assert report["labels"]["title"] == "Private title"
    assert report["local_task_id"] == task_id
    files = report["files"]
    assert set(files) == {"transcript", "summary"}
    for kind, path in (("transcript", transcript), ("summary", original)):
        assert files[kind]["sha256"] == hashlib.sha256(before[path]).hexdigest()
        assert files[kind]["size_bytes"] == len(before[path])
    assert files["summary"]["source_transcript_sha256"] == files["transcript"]["sha256"]
    assert files["summary"]["may_include_verbatim_quotes"] is True
    assert files["summary"]["revision"] is None
    assert "咖啡" not in json.dumps(report, ensure_ascii=False)
    assert str(workspace) not in both.output

    selected = runner.invoke(app, [*args, "summary", "--revision", revision])
    assert selected.exit_code == 0, selected.output
    summary = json.loads(selected.output)["files"]
    assert set(summary) == {"summary"}
    assert summary["summary"]["revision"] == revision
    assert summary["summary"]["sha256"] == hashlib.sha256(before[revised]).hexdigest()
    assert summary["summary"]["source_transcript_sha256"] == files["transcript"]["sha256"]
    assert "Private edit" not in selected.output
    assert snapshot() == before

    renamed = workspace.rename(tmp_path / "renamed")
    args[2] = str(renamed)
    assert runner.invoke(app, [*args, "both"]).output == both.output
    assert runner.invoke(app, [*args, "transcript", "--revision", revision]).exit_code == 1
    assert runner.invoke(app, [*args, "summary", "--revision", "../bad"]).exit_code == 1


def test_publication_preview_rejects_unsafe_inputs(tmp_path: Path) -> None:
    workspace = demo_workspace(tmp_path, "Private title")
    args = ["episode", "publication-preview", str(workspace), "--scope"]
    runner = CliRunner()
    linked = tmp_path / "linked"
    linked.symlink_to(workspace)
    assert runner.invoke(app, [*args[:2], str(linked), "--scope", "both"]).exit_code == 1
    fd = os.open(workspace, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert "already in use" in runner.invoke(app, [*args, "both"]).output
    finally:
        os.close(fd)
    original = next((workspace / "summary-tasks").glob("*/validated.json"))
    saved = original.rename(tmp_path / "original")
    result = runner.invoke(app, [*args, "transcript"])
    assert result.exit_code == 0
    assert set(json.loads(result.output)["files"]) == {"transcript"}
    assert runner.invoke(app, [*args, "summary"]).exit_code == 1
    original.symlink_to(saved)
    assert runner.invoke(app, [*args, "both"]).exit_code == 1
    original.unlink()
    data = json.loads(saved.read_bytes())
    data["locations"][0]["segment_id"] = "unknown"
    original.write_text(json.dumps(data))
    assert runner.invoke(app, [*args, "summary"]).exit_code == 1
    saved.replace(original)
    transcript = workspace / "transcription/transcript.json"
    transcript.write_bytes(transcript.read_bytes() + b" ")
    assert runner.invoke(app, [*args, "transcript"]).exit_code == 1
    receipt = transcript.with_name("receipt.json")
    updated = json.loads(receipt.read_bytes())
    updated["sha256"] = hashlib.sha256(transcript.read_bytes()).hexdigest()
    receipt.write_text(json.dumps(updated))
    assert runner.invoke(app, [*args, "summary"]).exit_code == 1


def test_private_publication_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    from autopodcast.episodes import publication_state as state
    from autopodcast.episodes.episode import EpisodeError
    from autopodcast.episodes.publication import PublicationScope
    from autopodcast.storage.json_input import JSONInputError

    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    store = tmp_path / "private"
    store.mkdir(mode=0o700)
    workspace = demo_workspace(inbox, "Original")
    owner = "a" * 32
    destination = "https://library.invalid"
    for i in range(257):
        (inbox / str(i)).touch()

    def plan(register: bool = False) -> state.Journal:
        return state.prepare(
            store, workspace, PublicationScope.SUMMARY, destination, owner, register=register
        )

    with pytest.raises(EpisodeError):
        plan()
    nested = inbox / "nested"
    nested.mkdir(mode=0o700)
    with pytest.raises(EpisodeError, match="separate"):
        state.prepare(
            Path("/" + str(nested)),
            workspace,
            PublicationScope.BOTH,
            destination,
            owner,
            register=True,
        )
    first = plan(True)
    episode = first.current.episode
    assert first.state == "draft"
    assert set(state.checked_files(first, workspace)) == {"summary"}
    workspace = workspace.rename(inbox / "moved")
    second = plan()
    assert second.current.episode == episode
    assert second.current.source == first.current.source
    assert second.current.summary == first.current.summary
    assert second.current.publication != first.current.publication
    with pytest.raises(EpisodeError):
        state.change(
            store, episode, "approve", state.digest(state.canonical(first.current)), workspace
        )
    confirmed = state.digest(state.canonical(second.current))

    def fail(*args: object) -> None:
        raise OSError("interrupt")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            state.change(store, episode, "approve", confirmed, workspace)
    assert state.find(store, episode) == second
    with monkeypatch.context() as patch:
        patch.setattr("time.time", lambda: second.current.expires + 1)
        with pytest.raises(EpisodeError, match="expired"):
            state.change(store, episode, "approve", confirmed, workspace)
    record = state.change(store, episode, "approve", confirmed, workspace)
    assert state.find(store, episode).consent == confirmed
    with pytest.raises(EpisodeError):
        plan()
    duplicate = shutil.copytree(workspace, inbox / "copied")
    with pytest.raises(EpisodeError, match="Duplicate"):
        state.checked_files(record, workspace)
    shutil.rmtree(duplicate)
    summary = next(workspace.glob("summary-tasks/*/validated.json"))
    summary.write_bytes(summary.read_bytes() + b" ")
    with pytest.raises(EpisodeError, match="changed"):
        state.checked_files(record, workspace)
    state.change(store, episode, "cancel", confirmed)
    third = plan()
    assert third.current.summary != second.current.summary
    assert third.history[0].source == third.current.source
    assert third.consent is None
    with monkeypatch.context() as patch:
        patch.setattr(state, "LIMIT", (store / (episode + ".json")).stat().st_size + 1)
        with pytest.raises(EpisodeError, match="full"):
            state.save(store, third)
    other = demo_workspace(inbox, "Same audio")
    match = state.prepare(
        store, other, PublicationScope.TRANSCRIPT, destination, owner, register=True
    )
    assert match.audio == first.audio and match.current.episode != episode
    assert set(state.checked_files(match, other)) == {"transcript"}
    third.state = "published"
    third.acknowledged = third.current.publication
    state.save(store, third)
    shutil.rmtree(workspace)
    pending = state.change(store, episode, "withdraw", state.digest(state.canonical(third.current)))
    assert pending.state == "withdrawal"
    assert state.find(store, episode) == pending
    path = store / (episode + ".json")
    path.write_bytes(path.read_bytes().replace(b"withdrawal", b"withdrawn"))
    with pytest.raises((JSONInputError, EpisodeError)):
        state.find(store, episode)


def test_expired_and_rejected_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from autopodcast.episodes.episode import EpisodeError
    from autopodcast.episodes.publication import PublicationScope
    from autopodcast.episodes.publication_state import (
        canonical,
        change,
        checked_files,
        digest,
        find,
        prepare,
    )
    from autopodcast.episodes.sync import Rejected, sync
    from autopodcast.storage.library import verify

    inbox = tmp_path / "inbox"
    journal = tmp_path / "journal"
    for path in (inbox, journal):
        path.mkdir(mode=0o700)
    workspace = demo_workspace(inbox, "Episode")
    origin = "https://library.invalid"

    def reject(destination: str, path: str, body: bytes | None) -> bytes:
        raise Rejected("rejected")

    def lose(destination: str, path: str, body: bytes | None) -> bytes:
        raise OSError

    for register in (True, False):
        record = prepare(
            journal, workspace, PublicationScope.SUMMARY, origin, "a" * 32, register=register
        )
        plan = record.current
        episode = plan.episode
        change(journal, episode, "approve", digest(canonical(plan)), workspace)
        if register:
            with pytest.raises(Rejected):
                sync(journal, episode, origin, workspace, reject)
            assert find(journal, episode).state == "cancelled"
        else:
            with pytest.raises(OSError):
                sync(journal, episode, origin, workspace, lose)
            with monkeypatch.context() as patch:
                patch.setattr("time.time", lambda plan=plan: plan.expires + 1)
                with pytest.raises(EpisodeError, match="Expired"):
                    sync(journal, episode, origin, workspace, lose)
            assert find(journal, episode).state == "reconcile"
            change(journal, episode, "withdraw", digest(canonical(plan)))
            payload = json.loads(checked_files(record, workspace)["summary"])
            payload["locations"][0]["start_ms"] = -1
            raw = json.dumps(payload).encode()
            assert plan.summary
            plan.summary.sha256 = digest(raw)
            plan.summary.size_bytes = len(raw)
            with pytest.raises(ValueError):
                verify(plan, {"summary": raw})


def test_expiry_during_journal_flush(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from autopodcast.episodes import publication_state as state
    from autopodcast.episodes.publication import PublicationScope
    from autopodcast.episodes.sync import Rejected, sync

    inbox = tmp_path / "inbox"
    journal = tmp_path / "journal"
    for path in (inbox, journal):
        path.mkdir(mode=0o700)
    workspace = demo_workspace(inbox, "Episode")
    origin = "https://library.invalid"
    plan = state.prepare(
        journal, workspace, PublicationScope.BOTH, origin, "a" * 32, register=True
    ).current
    state.change(journal, plan.episode, "approve", state.digest(state.canonical(plan)), workspace)

    def delayed(directory: Path, record: state.Journal) -> None:
        state.save(directory, record)
        monkeypatch.setattr("time.time", lambda: plan.expires + 1)

    monkeypatch.setattr("autopodcast.episodes.sync.save", delayed)
    with pytest.raises(Rejected, match="Expired"):
        sync(journal, plan.episode, origin, workspace, lambda *_: pytest.fail("sent expired data"))
    assert state.find(journal, plan.episode).state == "cancelled"
