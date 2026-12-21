"""Offline Phase 1 acceptance: synthetic WAV to an evidence-linked Markdown note."""

import fcntl
import hashlib
import html
import json
import os
import re
import subprocess
import wave
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

import autopodcast.cli as cli
import autopodcast.codex.codex_provider as codex_provider
import autopodcast.commands.summary_cli as summary_cli
import autopodcast.episodes.episode as episode
from autopodcast.codex.codex_provider import Settings
from autopodcast.codex.codex_usage import Execution, TokenCounts
from autopodcast.episodes.episode_labels import FILENAME as DISPLAY_FILE
from autopodcast.episodes.episode_preview import open_episode_preview
from autopodcast.speech.asr import ASRBackendError, ASRSegment

# Each window's text fits the byte budget alone; together they require two chunks.
EXCERPTS = ("合成內容：本機音訊。", "Synthetic evidence: local export.")
TITLE = "合成單集：[[PrivateEpisodeTitle]] / 第二集"
SHOW = "合成節目 ![[PrivateShowName.png]]"
RAW_TEXTS = tuple(excerpt + " " + "sample " * 650 + "end" for excerpt in EXCERPTS)
# Unsigned 8-bit WAV samples 129 and 130 convert to signed PCM values 256 and 512.
PCM_WINDOWS = (b"\x00\x01" * 320_000, b"\x00\x02" * 16_000)


def _call(*args: str, reply: str | None = None, code: int = 0) -> str:
    result = CliRunner().invoke(cli.app, list(args), input=reply)
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def _summary(manifest: dict[str, Any], evidence: list[tuple[str, str]]) -> dict[str, Any]:
    points = [{"text": quote, "segment_ids": [segment_id]} for segment_id, quote in evidence]
    return {
        **{
            k: manifest[k]
            for k in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
        },
        "coverage": {"status": "complete", "chunk_ids": manifest["chunk_ids"]},
        "tldr": points,
        "executive_summary": points,
        "detailed_summary": points,
        "key_points": points,
        "chapters": [],
        "concepts": [],
        "claims": [],
        "quotes": [{"quote": quote, "segment_ids": [segment_id]} for segment_id, quote in evidence],
        "references": [],
        "critical_analysis": [],
        "actionable_insights": [],
        "open_questions": [],
    }


class FakeASR:
    model_id = "phase1-offline-fixture"
    checkpoint_key = "phase1-offline-fixture-v1"

    def __init__(self) -> None:
        self.windows = 0

    def transcribe(self, pcm: bytes) -> list[ASRSegment]:
        index = self.windows
        assert pcm == PCM_WINDOWS[index]
        self.windows += 1
        return [ASRSegment(0, len(pcm) // 32, RAW_TEXTS[index])]


def test_episode_status_does_not_start_a_workspace(tmp_path: Path) -> None:
    audio = tmp_path / "synthetic.wav"
    audio.write_bytes(b"synthetic placeholder; not decoded")
    workspace = episode.create_workspace(audio, tmp_path / "episode", "x-asr", "en")
    before = sorted(workspace.rglob("*"))
    status = ("episode", "status", str(workspace))
    report = json.loads(_call(*status))
    assert report["state"] == "transcription_pending" and report["checkpoint"] is None
    assert report["model"] == "x-asr" and report["language"] == "en"
    assert "title" not in report and "show" not in report
    assert not (workspace / DISPLAY_FILE).exists()
    os.symlink(workspace, tmp_path / "alias")
    listing = ("episode", "list", str(tmp_path))
    [row] = json.loads(_call(*listing))["episodes"]
    assert row["workspace"] == str(workspace) and row["state"] == "transcription_pending"
    assert sorted(workspace.rglob("*")) == before
    renamed = ("episode", "rename", str(workspace))
    assert json.loads(_call(*renamed, "--title", "第二集", "--show", "節目"))["title"] == "第二集"
    assert json.loads(_call(*renamed, "--show", "")) == {"title": "第二集", "show": None}
    [row] = json.loads(_call(*listing))["episodes"]
    assert row["title"] == "第二集" and "show" not in row
    assert json.loads(_call(*status))["task_id"] == report["task_id"]
    assert sorted(workspace.rglob("*")) == sorted([*before, workspace / DISPLAY_FILE])
    link = tmp_path / "workspace-link"
    link.symlink_to(workspace, target_is_directory=True)
    assert "Cannot read episode files" in _call("episode", "status", str(link), code=1)


def test_episode_workspace_rejects_shared_writable_ancestors(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    workspace = shared / "episode"
    source = tmp_path / "synthetic.wav"
    source.write_bytes(b"local bytes must not be ingested")
    expected = "shared writable ancestor"
    assert expected in _call(
        "episode", "prepare", str(source), str(workspace), "--model-dir", str(tmp_path), code=1
    )
    assert not workspace.exists()
    workspace.mkdir(mode=0o700)
    assert expected in _call("episode", "resume", str(workspace), code=1)
    assert not list(workspace.iterdir())


@pytest.mark.parametrize("route", ["manual", "supervised"])
def test_episode_workspace_resumes_local_audio_to_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    workspace, source, notes = (tmp_path / name for name in ("episode", "synthetic.wav", "notes"))
    notes.mkdir(mode=0o700)
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x81" * 320_000 + b"\x82" * 16_000)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    def forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError("unexpected provider or ASR initialization")

    monkeypatch.setattr(codex_provider, "run_bounded", forbid)
    monkeypatch.setattr(summary_cli, "LocalCodex", forbid)

    class InterruptedASR(FakeASR):
        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            if self.windows:
                raise ASRBackendError("Synthetic failure after one window")
            return super().transcribe(pcm)

    interrupted = InterruptedASR()
    monkeypatch.setattr(cli, "WhisperSmallBackend", lambda _: interrupted)
    monkeypatch.setattr(cli, "XASRBackend", forbid)
    start = ("episode", "prepare", str(source), str(workspace), "--model-dir", str(tmp_path))
    invalid_label = _call(*start, "--title", "private\nforged label", code=1)
    assert "visible single lines" in invalid_label and "forged label" not in invalid_label
    assert not workspace.exists()
    assert "failed" in _call(
        *start,
        "--model",
        "whisper-small",
        "--language",
        "en",
        "--title",
        TITLE,
        "--show",
        SHOW,
        code=1,
    )
    assert not (workspace / "transcription").exists()
    cloud = ("--workspace", "--model", "gpt-6-luna", "--effort", "medium", "--included-only")
    first_map = ("summary", "codex-map", str(workspace), "c001", *cloud)
    next_step = ("episode", "summarize-next", str(workspace))
    next_cloud = (*next_step, *cloud[1:])
    if route == "supervised":
        monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
        assert "Transcription is unfinished" in _call(*first_map, reply="y\n", code=1)
        assert "Transcription is unfinished" in _call(*next_cloud, reply="y\n", code=1)
        assert not (workspace / "summary-tasks").exists()
    assert len(list((workspace / "checkpoint-windows").glob("*.json"))) == 1
    assert interrupted.windows == 1
    assert "already exists" in _call(*start, code=1)
    source.unlink()
    status = ("episode", "status", str(workspace))
    before = sorted(workspace.rglob("*"))
    with monkeypatch.context() as context:
        context.setattr(cli, "WhisperSmallBackend", forbid)
        context.setattr(episode, "load_stored_audio", forbid)
        context.setattr(episode, "transcribe_stored_audio", forbid)
        context.setattr(episode, "write_subtitles", forbid)
        report = json.loads(_call(*status))
    assert report["state"] == "transcription_pending" and report["audio_sha256"] == digest
    assert (report["title"], report["show"]) == (TITLE, SHOW)
    assert (workspace / DISPLAY_FILE).stat().st_mode & 0o777 == 0o600
    assert report["checkpoint"] == {
        "version": 3,
        "saved_windows": 1,
        "stored_results_verified": True,
        "source_pcm_verified": False,
    }
    assert sorted(workspace.rglob("*")) == before
    checkpoint = workspace / "checkpoint.json"
    raw_checkpoint = checkpoint.read_bytes()
    parked_checkpoint = tmp_path / "parked-checkpoint.json"
    checkpoint.rename(parked_checkpoint)
    assert "Checkpoint identity is missing" in _call(*status, code=1)
    assert not checkpoint.exists()
    parked_checkpoint.rename(checkpoint)
    checkpoint.write_text(json.dumps(json.loads(raw_checkpoint) | {"audio_sha256": "0" * 64}))
    assert "Checkpoint audio hash does not match" in _call(*status, code=1)
    checkpoint.write_bytes(raw_checkpoint)
    resume = ("episode", "resume", str(workspace))
    assert "--model-dir" in _call(*resume, code=1)

    resumed = FakeASR()
    resumed.windows = 1
    monkeypatch.setattr(cli, "WhisperSmallBackend", lambda _: resumed)
    result = json.loads(_call(*resume, "--model-dir", str(tmp_path), "--prepare-next"))
    assert resumed.windows == 2  # Only the second PCM window reached the new backend.
    assert result["model"] == "whisper-small" and result["audio_sha256"] == digest
    assert result["duration_check"] == "checked" and result["subtitle_errors"] == {}
    assert set(result["subtitles"]) == {"srt", "vtt"}
    transcript = Path(result["transcript"])
    raw = transcript.read_bytes()
    assert [segment["raw_text"] for segment in json.loads(raw)["segments"]] == list(RAW_TEXTS)
    assert "00:00:20,000 --> 00:00:21,000" in Path(result["subtitles"]["srt"]).read_text()
    assert "00:00:20.000 --> 00:00:21.000" in Path(result["subtitles"]["vtt"]).read_text()
    task_id = result["summary"]["task_id"]
    response = tmp_path / "response.json"
    common = ("--transcript", str(transcript), "--data-dir", str(workspace))
    monkeypatch.setattr(cli, "WhisperSmallBackend", forbid)
    assert result == json.loads(_call(*resume, "--prepare-next"))
    destination = ("--export-dir", str(notes))
    reduce_cloud = ("summary", "codex-reduce", str(workspace), *cloud, *destination)
    task_dir = workspace / "summary-tasks" / task_id
    preview_args = ("episode", "preview-data", str(workspace))
    assert "needs a validated episode summary" in _call(*preview_args, code=1)
    assert not (task_dir / "validated.json").exists()
    parked_task = tmp_path / "parked-task"
    task_dir.rename(parked_task)
    report = json.loads(_call(*status))
    assert report["state"] == "summary_preparation_pending" and not task_dir.exists()
    assert report["transcript"] == str(transcript) and report["duration_check"] == "checked"
    parked_task.rename(task_dir)
    report = json.loads(_call(*status))
    assert report["state"] == "summary" and report["summary"]["next"] == "map"
    assert report["export"] == {"state": "not_recorded"}
    assert (report["title"], report["show"]) == (TITLE, SHOW)
    if route == "supervised":
        assert "--included-only" in _call(*first_map[:-1], reply="y\n", code=1)
        preview = json.loads(_call(*next_step))
        assert preview["next"] == "map" and preview["chunk"] == "c001"
        assert "--included-only" in _call(*next_cloud[:-1], reply="y\n", code=1)
        assert "--model and --effort" in _call(*next_step, "--included-only", code=1)
        with monkeypatch.context() as context:
            context.setattr(summary_cli, "_interactive_terminal", lambda: False)
            assert "piped confirmation" in _call(*first_map, reply="y\n", code=1)
            assert "piped confirmation" in _call(*next_cloud, reply="y\n", code=1)
        for override in (common[:2], common[2:]):
            assert "Do not combine" in _call(*first_map, *override, reply="y\n", code=1)
        assert "Provide --transcript" in _call(*first_map[:4], *cloud[1:], reply="y\n", code=1)
        with monkeypatch.context() as context:
            context.setattr(summary_cli, "LocalCodex", lambda: FakeMapRunner(0))
            assert "incomplete" in _call(*reduce_cloud, reply="y\n", code=1)
        assert not (task_dir / "codex-usage").exists()
        lock = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert "already in use" in _call(*first_map, reply="y\n", code=1)
            assert "already in use" in _call(*next_cloud, reply="y\n", code=1)
            assert "already in use" in _call(*status, code=1)
        finally:
            os.close(lock)
    for index in range(2):
        plan = json.loads(_call(*resume, "--prepare-next"))["summary"]
        manifest = json.loads((Path(plan["package"]) / "manifest.json").read_bytes())
        assert plan["next"] == "map" and plan["validated_maps"] == index
        assert plan["task_id"] == task_id and manifest["language"] == "en"
        if route == "manual" and index == 0:
            retained = task_dir / f"unvalidated-c001-{'a' * 32}.json"
            item = _summary(manifest, [("segment-1", EXCERPTS[0])])
            item["quotes"][0]["segment_ids"] = ["segment-2"]
            rejected = json.dumps(item, ensure_ascii=False).encode()
            retained.write_bytes(rejected)
            report = _call(*resume, "--prepare-next", *destination)
            assert EXCERPTS[0] not in report
            reviewed = json.loads(report)["summary"]
            assert reviewed["next"] == "review_map" and reviewed["path"] == str(retained)
            listed = _call(*status)
            assert EXCERPTS[0] not in listed
            assert json.loads(listed)["summary"] == reviewed
            blocked = CliRunner().invoke(cli.app, list(next_cloud), input="y\n")
            assert blocked.exit_code == 0 and "No request sent" in blocked.stderr
            assert json.loads(blocked.stdout)["path"] == str(retained)
            assert EXCERPTS[0] not in blocked.output and "Cloud transfer" not in blocked.output
            recovery = reviewed["recovery"]
            draft = Path(recovery["draft"])
            assert not draft.exists() and not (task_dir / "map-results").exists()
            repair = recovery["repair_argv"][1:]
            assert "Do not combine" in _call(*repair, *common[:2], code=1)
            assert json.loads(_call(*repair))["reassigned_quotes"] == 1
            assert draft.stat().st_mode & 0o777 == 0o600 and retained.read_bytes() == rejected
            assert not (task_dir / "map-results").exists()
            assert "already exists" in _call(*repair, code=1)
            assert Path(json.loads(_call(*recovery["import_argv"][1:]))["validated"]).is_file()
        elif route == "manual":
            point = (f"segment-{index + 1}", EXCERPTS[index])
            response.write_text(json.dumps(_summary(manifest, [point])), encoding="utf-8")
            _call("summary", "map-import", task_id, plan["chunk"], str(response), *common)
        else:
            fake = FakeMapRunner(index)
            monkeypatch.setattr(summary_cli, "LocalCodex", lambda runner=fake: runner)
            send = ("summary", "codex-map", str(workspace), plan["chunk"], *cloud)
            assert "Cancelled" in _call(*next_cloud, reply="n\n") and fake.calls == 0
            sent = _call(*next_cloud, reply="y\n")
            assert f"task={task_id}, chunk={plan['chunk']}" in sent
            assert "model=gpt-6-luna, effort=medium" in sent
            assert "already exists" in _call(*send, reply="y\n", code=1) and fake.calls == 1
            progress = json.loads(_call(*next_step))
            assert progress["validated_maps"] == index + 1
            assert progress["next"] == ("map" if index == 0 else "reduce")
    plan = json.loads(_call(*resume, "--prepare-next"))["summary"]
    assert plan["next"] == "reduce"
    manifest = json.loads((Path(plan["package"]) / "manifest.json").read_bytes())
    response.write_text(
        json.dumps(
            _summary(
                manifest,
                list(
                    zip(
                        ("segment-1", "segment-2"),
                        EXCERPTS,
                        strict=True,
                    )
                ),
            )
        ),
        encoding="utf-8",
    )
    if route == "manual":
        rejected = json.loads(response.read_bytes())
        rejected["quotes"][0]["quote"] = "private rejected reduce quote"
        retained = task_dir / f"codex-reduce-response-{'b' * 32}.json"
        original = json.dumps(rejected).encode()
        retained.write_bytes(original)
        report = _call(*resume, "--prepare-next", *destination)
        assert "private rejected reduce quote" not in report
        reviewed = json.loads(report)["summary"]
        assert reviewed["next"] == "review_reduce" and reviewed["path"] == str(retained)
        blocked = CliRunner().invoke(cli.app, [*next_cloud, *destination], input="y\n")
        assert blocked.exit_code == 0 and "No request sent" in blocked.stderr
        assert json.loads(blocked.stdout)["next"] == "review_reduce"
        assert "private rejected reduce quote" not in blocked.output
        saved_map = task_dir / "map-results" / "c002.json"
        parked_map = tmp_path / "parked-map.json"
        saved_map.rename(parked_map)
        blocked = CliRunner().invoke(cli.app, [*next_cloud, *destination], input="y\n")
        mixed = json.loads(blocked.stdout)
        assert blocked.exit_code == 0 and "No request sent" in blocked.stderr
        assert mixed["next"] == "review_reduce" and mixed["validated_maps"] == 1
        assert mixed["path"] == str(retained) and not saved_map.exists()
        parked_map.rename(saved_map)
        recovery = reviewed["recovery"]
        assert not list(notes.iterdir())
        draft = Path(recovery["draft"])
        final = task_dir / "validated.json"
        assert not draft.exists() and not final.exists()
        import_argv = recovery["import_argv"][1:]
        invalid = _call(
            "summary",
            "reduce-import",
            str(workspace),
            str(retained),
            "--workspace",
            *destination,
            code=1,
        )
        assert "Quote not found" in invalid and "private rejected reduce quote" not in invalid
        repair = recovery["repair_argv"][1:]
        assert "Do not combine" in _call(*repair, *common[:2], code=1)
        refused = _call(*repair, code=1)
        assert "--drop-unmatched" in refused and "private rejected reduce quote" not in refused
        assert not draft.exists() and not final.exists() and not list(notes.iterdir())
        receipt = json.loads(_call(*repair, "--drop-unmatched"))
        assert receipt["reassigned_quotes"] == 0 and receipt["dropped_quotes"] == 1
        assert not final.exists() and not list(notes.iterdir())
        assert draft.stat().st_mode & 0o777 == 0o600 and retained.read_bytes() == original
        exported = json.loads(_call(*import_argv, *destination))
        assert retained.read_bytes() == original
        assert json.loads(final.read_bytes())["summary"] == rejected | {
            "quotes": rejected["quotes"][1:]
        }
    else:

        class FakeReduce:
            calls = 0

            def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
                assert settings == Settings("gpt-6-luna", "medium")
                for marker in (b"PrivateEpisodeTitle", b"PrivateShowName"):
                    assert marker not in request and marker not in schema
                assert schema == (Path(plan["package"]) / "summary.schema.json").read_bytes()
                for name in ("maps.jsonl", "evidence.jsonl", "manifest.json", "prompt.md"):
                    assert (Path(plan["package"]) / name).read_bytes() in request
                assert "already in use" in _call(*resume, code=1)
                self.calls += 1
                return response.read_bytes()

        fake_reduce = FakeReduce()
        monkeypatch.setattr(summary_cli, "LocalCodex", lambda: fake_reduce)
        assert "--export-dir" in _call(*next_cloud, reply="y\n", code=1)
        assert "Export directory must exist" in _call(
            *next_cloud, "--export-dir", str(notes / "missing"), reply="y\n", code=1
        )
        assert "Cancelled" in _call(*next_cloud, *destination, reply="n\n")
        assert fake_reduce.calls == 0
        sent = _call(*next_cloud, *destination, reply="y\n")
        assert f"task={task_id}, stage=reduce" in sent
        exported = json.loads(sent.splitlines()[-1])
        assert "already exists" in _call(*reduce_cloud, reply="y\n", code=1)
        assert fake_reduce.calls == 1
        assert len(list((task_dir / "codex-usage").glob("*.json"))) == 3
    if route == "manual":

        def snapshot() -> dict[Path, bytes | None]:
            return {
                path: path.read_bytes() if path.is_file() else None for path in workspace.rglob("*")
            }

        before_preview = snapshot()
        report = json.loads(_call(*preview_args))
        assert snapshot() == before_preview
        assert report["version"] == 1 and report["episode_id"] == f"sha256:{digest}"
        assert report["labels"] == {"title": TITLE, "show": SHOW}
        assert set(report) == {"version", "episode_id", "audio", "labels", "segments", "sections"}
        assert set(report["audio"]) == {"sha256", "size_bytes"}
        stored = workspace / "audio" / digest
        assert report["audio"] == {"sha256": digest, "size_bytes": stored.stat().st_size}
        assert str(workspace) not in json.dumps(report)
        segments = {row["id"]: row for row in report["segments"]}
        assert [row["raw_text"] for row in segments.values()] == list(RAW_TEXTS)
        assert [(row["start_ms"], row["end_ms"]) for row in segments.values()] == [
            (0, 20_000),
            (20_000, 21_000),
        ]

        def entry(text: str, sid: str) -> dict[str, object]:
            return {
                "text": text,
                "segment_ids": [sid],
                "speaker": None,
                "verification_status": None,
                "ai_context": None,
                "translation": None,
            }

        points = [entry(EXCERPTS[0], "segment-1"), entry(EXCERPTS[1], "segment-2")]
        assert report["sections"] == [
            {"id": key, "entries": points}
            for key in ("tldr", "executive_summary", "detailed_summary", "key_points")
        ] + [{"id": "quotes", "entries": points[1:]}]
        assert {
            sid
            for section in report["sections"]
            for item in section["entries"]
            for sid in item["segment_ids"]
        } == set(segments)
        other = tmp_path / "other-audio.wav"
        with open_episode_preview(workspace) as (_, audio):
            assert audio.tell() == 0
            lock = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(lock)
            stored.rename(other)
            stored.write_bytes(b"not a WAV")
            try:
                with wave.open(audio, "rb") as playback:
                    assert playback.getnframes() == 21 * playback.getframerate()
            finally:
                other.replace(stored)
        assert audio.closed
        lock = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert "already in use" in _call(*preview_args, code=1)
        finally:
            os.close(lock)
        audio_bytes = stored.read_bytes()
        stored.write_bytes(b"?" + audio_bytes[1:])
        assert "incorrect content" in _call(*preview_args, code=1)
        stored.write_bytes(audio_bytes)
        stored.rename(other)
        stored.symlink_to(other)
        assert "cannot safely verify" in _call(*preview_args, code=1)
        stored.unlink()
        other.rename(stored)
    note = Path(exported["note"])
    assert note.parent == notes and not exported["reused_note"]
    assert note.name.startswith("Episode-合成單集-") and re.search(r"-[0-9a-f]{64}\.md$", note.name)
    markdown = note.read_text(encoding="utf-8")
    frontmatter, _, body = markdown.removeprefix("---\n").partition("\n---\n")
    assert "PrivateEpisodeTitle" not in frontmatter and "PrivateShowName" not in frontmatter
    assert f"# {TITLE}" in html.unescape(body) and f"節目：{SHOW}" in html.unescape(body)
    assert "[[PrivateEpisodeTitle]]" not in body and "![[PrivateShowName.png]]" not in body
    edited = markdown + "我的手寫筆記\n"
    note.write_text(edited, encoding="utf-8")
    standalone = _call("export", task_id, *common, *destination)
    assert json.loads(standalone) == {"path": str(note), "reused": True}
    assert note.read_text(encoding="utf-8") == edited
    receipt = json.loads(_call(*status))["export"]
    assert receipt["state"] == "available" and receipt["path"] == str(note)
    moved = notes / "moved.md"
    note.rename(moved)
    assert json.loads(_call(*status))["export"]["state"] == "missing"
    moved.rename(note)
    rename = ("episode", "rename", str(workspace), "--title", "更新標題")
    assert json.loads(_call(*rename))["title"] == "更新標題"
    newer = json.loads(_call(*next_step, *destination))
    assert Path(newer["note"]).name.startswith("Episode-更新標題-")
    assert note.read_text(encoding="utf-8") == edited and transcript.read_bytes() == raw
    assert json.loads(_call(*status))["export"]["path"] == newer["note"]
    assert len(list((workspace / "summary-tasks").iterdir())) == 1
    srt = Path(result["subtitles"]["srt"])
    srt.write_bytes(b"manually edited subtitle")
    report = json.loads(_call(*resume, "--export-dir", str(notes)))
    assert set(report["subtitle_errors"]) == {"srt"} and set(report["subtitles"]) == {"vtt"}
    assert report["summary"]["reused_note"] and srt.read_bytes() == b"manually edited subtitle"
    monkeypatch.setattr(summary_cli, "LocalCodex", forbid)
    monkeypatch.setattr(summary_cli, "_interactive_terminal", forbid)
    assert json.loads(_call(*next_step))["next"] == "export"
    assert json.loads(_call(*status))["summary"]["next"] == "export"
    assert json.loads(_call(*next_step, *destination))["reused_note"]
    final = Path(exported["validated"])
    final.write_bytes(b"private invalid summary sentinel")
    assert "private invalid summary sentinel" not in _call(*preview_args, code=1)
    blocked = CliRunner().invoke(cli.app, [*next_cloud, *destination], input="y\n")
    assert blocked.exit_code == 0 and "No request sent" in blocked.stderr
    assert json.loads(blocked.stdout)["next"] == "invalid_summary"
    assert "private invalid summary sentinel" not in blocked.output
    assert final.read_bytes() == b"private invalid summary sentinel"
    transcript.write_bytes(raw + b"\n")
    assert "hash does not match" in _call(*resume, code=1)
    assert "hash does not match" in _call(*next_step, code=1)
    assert "hash does not match" in _call(*status, code=1)
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    if route == "supervised":
        monkeypatch.setattr(summary_cli, "LocalCodex", forbid)
        assert "hash does not match" in _call(*first_map, reply="y\n", code=1)
        assert "hash does not match" in _call(*reduce_cloud, reply="y\n", code=1)


class FakeMapRunner:
    def __init__(self, index: int) -> None:
        self.index = index
        self.calls = 0

    def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
        self.calls += 1
        assert settings == Settings("gpt-6-luna", "medium")
        assert {"coverage", "quotes"} <= json.loads(schema)["properties"].keys()
        for marker in (b"PrivateEpisodeTitle", b"PrivateShowName"):
            assert marker not in request and marker not in schema
        _, payload = request.split(b"\nMANIFEST JSON:\n", 1)
        metadata, rows = payload.split(b"\nTRANSCRIPT JSONL:\n", 1)
        manifest = json.loads(metadata)
        chunk_id = f"c{self.index + 1:03d}"
        segment_id = f"segment-{self.index + 1}"
        assert manifest["chunk_ids"] == [chunk_id]
        assert rows.endswith(b"\nEND DATA.\n")
        [row] = [json.loads(line) for line in rows.removesuffix(b"\nEND DATA.\n").splitlines()]
        assert (row["chunk_id"], row["segment_id"], row["raw_text"]) == (
            chunk_id,
            segment_id,
            RAW_TEXTS[self.index],
        )
        return json.dumps(_summary(manifest, [(segment_id, EXCERPTS[self.index])])).encode()


@pytest.mark.parametrize("route", ["manual", "supervised", "repair", "export-failure"])
def test_offline_episode_to_obsidian_with_incremental_maps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    def forbid_codex_process(*args: object, **kwargs: object) -> bytes:
        raise AssertionError("the offline acceptance test must not start Codex")

    monkeypatch.setattr(codex_provider, "run_bounded", forbid_codex_process)
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    asr = FakeASR()
    monkeypatch.setattr(cli, "XASRBackend", lambda _: asr)
    audio, transcript = tmp_path / "synthetic.wav", tmp_path / "transcript.json"
    data, notes = tmp_path / "data", tmp_path / "notes"
    notes.mkdir(mode=0o700)
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x81" * 320_000 + b"\x82" * 16_000)
    audio_bytes = audio.read_bytes()
    digest = hashlib.sha256(audio_bytes).hexdigest()
    store = ("--data-dir", str(data))
    ingested = json.loads(_call("ingest", str(audio), *store))
    assert ingested["sha256"] == digest and not ingested["reused"]
    assert Path(ingested["path"]).read_bytes() == audio_bytes
    # Observe the actual subprocess launches without replacing either executable.
    with monkeypatch.context() as context:
        launch = Mock(wraps=subprocess.Popen)
        context.setattr("autopodcast.audio.subprocess.Popen", launch)
        decoded = json.loads(
            _call(
                "transcribe",
                str(audio),
                "--model-dir",
                str(tmp_path),
                "--output",
                str(transcript),
                *store,
            )
        )
    assert [call.args[0][0] for call in launch.call_args_list] == ["ffprobe", "ffmpeg"]
    assert decoded["audio_sha256"] == digest and decoded["reused_audio"]
    assert decoded["duration_check"] == "checked"
    assert asr.windows == decoded["segments"] == 2
    original = transcript.read_bytes()
    source = json.loads(original)
    assert source["episode_id"] == f"sha256:{digest}"
    ids = ["segment-1", "segment-2"]
    bounds = [(0, 20_000), (20_000, 21_000)]
    assert [(s["id"], s["start_ms"], s["end_ms"], s["raw_text"]) for s in source["segments"]] == [
        (segment_id, start, end, text)
        for segment_id, (start, end), text in zip(ids, bounds, RAW_TEXTS, strict=True)
    ]
    for extension, decimal in (("srt", ","), ("vtt", ".")):
        output = transcript.with_suffix(f".{extension}")
        _call("subtitles", str(transcript), "--output", str(output))
        text = output.read_text(encoding="utf-8")
        for start, end, excerpt in zip((0, 20), (20, 21), EXCERPTS, strict=True):
            times = f"00:00:{start:02d}{decimal}000 --> 00:00:{end:02d}{decimal}000"
            assert f"{times}\n{excerpt}" in text

    task = json.loads(_call("summary", "prepare", str(transcript), *store))
    task_id, package = task["task_id"], Path(task["package"])
    selection = ("--transcript", str(transcript), *store)
    resume = ("summary", "resume", task_id, *selection)
    map_options = ("--model", "gpt-6-luna", "--effort", "medium", "--included-only")
    one, two = (
        ("summary", "codex-map", task_id, chunk, *selection, *map_options)
        for chunk in ("c001", "c002")
    )
    assert json.loads((package / "manifest.json").read_bytes())["chunk_ids"] == ["c001", "c002"]
    initial = FakeMapRunner(0)
    monkeypatch.setattr(summary_cli, "LocalCodex", lambda: initial)
    _call(*one, reply="y\n")
    first_map = package / "map-results/c001.json"
    saved_first = first_map.read_bytes()
    assert initial.calls == 1
    assert "Cancelled" in _call(*two, reply="n\n")
    assert initial.calls == 1 and not (package / "map-results/c002.json").exists()
    progress = json.loads(_call(*resume, "--prepare-next"))
    assert progress["next"] == "map" and progress["chunk"] == "c002"
    assert progress["validated_maps"] == 1
    assert Path(progress["package"]) == package / "maps/c002"
    assert initial.calls == 1 and first_map.read_bytes() == saved_first
    assert "incomplete" in _call("summary", "reduce-prepare", task_id, *selection, code=1)
    destination = ("--export-dir", str(notes))
    export = ("export", task_id, *selection, *destination)
    reduce_cloud = ("summary", "codex-reduce", task_id, *selection, *destination, *map_options)
    assert "incomplete" in _call(*reduce_cloud, reply="y\n", code=1)
    assert initial.calls == 1
    _call(*export, code=1)
    assert not (package / "reduce").exists() and not list(notes.iterdir())

    # New runner and CLI invocations use the existing task files, not in-memory progress.
    resumed = FakeMapRunner(1)
    monkeypatch.setattr(summary_cli, "LocalCodex", lambda: resumed)
    assert "already exists" in _call(*one, reply="y\n", code=1)
    assert resumed.calls == 0 and first_map.read_bytes() == saved_first
    _call(*two, reply="y\n")
    assert resumed.calls == 1 and first_map.read_bytes() == saved_first

    plan = json.loads(_call(*resume, "--prepare-next"))
    assert plan["next"] == "reduce" and plan["validated_maps"] == 2
    assert resumed.calls == 1
    reduce_dir = Path(plan["package"])
    manifest = json.loads((reduce_dir / "manifest.json").read_bytes())
    maps = [json.loads(row) for row in (reduce_dir / "maps.jsonl").read_bytes().splitlines()]
    evidence = [
        json.loads(row) for row in (reduce_dir / "evidence.jsonl").read_bytes().splitlines()
    ]
    assert [row["chunk_id"] for row in maps] == manifest["chunk_ids"] == ["c001", "c002"]
    assert [(row["segment_id"], row["raw_text"]) for row in evidence] == list(
        zip(ids, RAW_TEXTS, strict=True)
    )
    _call(*export, code=1)
    assert not list(notes.iterdir())
    response = tmp_path / "synthetic-reduce.json"
    import_reduce = ("summary", "reduce-import", task_id, str(response), *selection, *destination)
    final = _summary(manifest, list(zip(ids, EXCERPTS, strict=True)))
    for change, diagnostic in (
        ({"coverage": {"status": "complete", "chunk_ids": ["c001"]}}, "coverage"),
        ({"transcript_hash": "0" * 64}, "does not match"),
        ({"quotes": [{"quote": EXCERPTS[0], "segment_ids": [ids[1]]}]}, "Quote not found"),
    ):
        response.write_text(json.dumps(final | change), encoding="utf-8")
        assert diagnostic in _call(*import_reduce, code=1)
        assert not (package / "validated.json").exists()
        _call(*export, code=1)
        assert not list(notes.iterdir())

    class FakeReduceRunner:
        calls = 0

        def execute(self, request: bytes, schema: bytes, settings: Settings) -> Execution:
            self.calls += 1
            assert settings == Settings("gpt-6-luna", "medium", usage_events=True)
            for name in ("maps.jsonl", "evidence.jsonl", "manifest.json", "prompt.md"):
                assert (reduce_dir / name).read_bytes() in request
            assert schema == (reduce_dir / "summary.schema.json").read_bytes()
            assert b"RIFF" not in request
            value = (
                final
                if route != "repair"
                else final | {"quotes": [{"quote": "private sentinel", "segment_ids": [ids[0]]}]}
            )
            return Execution(
                json.dumps(value).encode(),
                TokenCounts(input_tokens=1000, cached_input_tokens=200, output_tokens=500),
            )

    fake = FakeReduceRunner()

    def execute(
        provider: codex_provider.LocalCodex, request: bytes, schema: bytes, settings: Settings
    ) -> Execution:
        assert type(provider) is codex_provider.LocalCodex
        return fake.execute(request, schema, settings)

    monkeypatch.setattr(summary_cli, "LocalCodex", codex_provider.LocalCodex)
    monkeypatch.setattr(codex_provider.LocalCodex, "execute", execute)
    monkeypatch.setattr(summary_cli, "_CODEX_USAGE_EVENTS", True)
    assert "Confirm subscription-only billing" in _call(*reduce_cloud[:-1], reply="y\n", code=1)
    with monkeypatch.context() as context:
        context.setattr(summary_cli, "_interactive_terminal", lambda: False)
        assert "piped confirmation is not supported" in _call(*reduce_cloud, reply="y\n", code=1)
    assert "Cancelled" in _call(*reduce_cloud, reply="n\n")
    assert fake.calls == 0 and not list(notes.iterdir())
    if route in {"supervised", "export-failure"}:
        if route == "export-failure":
            with monkeypatch.context() as context:

                def fail_export(*args: object) -> None:
                    raise OSError("private problem")

                context.setattr(summary_cli, "export_note", fail_export)
                context.setattr(summary_cli, "_report_usage", fail_export)
                result = CliRunner().invoke(cli.app, list(reduce_cloud), input="y\n")
            assert result.exit_code == 1 and "Run the local export" in result.stderr
            assert "private problem" not in result.output and not list(notes.iterdir())
            finished = json.loads(result.stdout.splitlines()[-1])
            assert Path(finished["validated"]).is_file()
            plan = json.loads(_call(*resume))
            assert plan["next"] == "export" and Path(plan["path"]) == package / "validated.json"
            assert not list(notes.iterdir())
            note_receipt = json.loads(_call(*resume, *destination))
            finished.update(note=note_receipt["note"], reused_note=note_receipt["reused_note"])
        else:
            result = CliRunner().invoke(cli.app, list(reduce_cloud), input="y\n")
            assert result.exit_code == 0, result.output
            assert "2 map summaries, 2 raw evidence rows" in result.stdout
            assert "requested_speed=standard" in result.stderr and "total=1500" in result.stderr
            assert "Codex credits" in result.stderr and "not a charge" in result.stderr
            assert "Codex usage" not in result.stdout
            finished = json.loads(result.stdout.splitlines()[-1])
    else:
        if route == "repair":
            receipt = _call(*reduce_cloud, reply="y\n", code=1)
            assert "Quote not found" in receipt and "private sentinel" not in receipt
            assert "total=1500" in receipt
            assert "unvalidated response saved locally" in receipt and not list(notes.iterdir())
            assert not (package / "validated.json").exists()
            [saved] = list(package.glob("codex-reduce-response-*.json"))
            review = _call(*resume, "--prepare-next", *destination)
            assert "private sentinel" not in review
            plan = json.loads(review)
            assert plan["next"] == "review_reduce" and Path(plan["path"]) == saved
            assert plan["response_count"] == 1 and "package" not in plan and "note" not in plan
            assert fake.calls == 1
            assert saved.stat().st_mode & 0o777 == 0o600
            recovered = json.loads(saved.read_bytes())
            assert recovered["quotes"][0]["quote"] == "private sentinel"
            recovered["quotes"] = final["quotes"]
            assert recovered == final
        response.write_text(json.dumps(final), encoding="utf-8")
        finished = json.loads(_call(*import_reduce))
    assert fake.calls == int(route != "manual")
    assert "already exists" in _call(*reduce_cloud, reply="y\n", code=1)
    assert fake.calls == int(route != "manual")
    receipts = [json.loads(path.read_bytes()) for path in (package / "codex-usage").glob("*.json")]
    reduce_receipts = [record for record in receipts if record["stage"] == "reduce"]
    assert len(receipts) == 2 + len(reduce_receipts)
    assert len(reduce_receipts) == int(route != "manual")
    if reduce_receipts:
        assert reduce_receipts[0]["tokens"]["uncached_input_tokens"] == 800
        assert reduce_receipts[0]["state"] == "response_received"
    complete = Path(finished["validated"])
    validated = json.loads(complete.read_bytes())
    assert validated["summary"]["coverage"] == {"status": "complete", "chunk_ids": ["c001", "c002"]}
    assert [(s["segment_id"], s["start_ms"], s["end_ms"]) for s in validated["locations"]] == [
        (segment_id, start, end) for segment_id, (start, end) in zip(ids, bounds, strict=True)
    ]
    note = Path(finished["note"])
    assert note.parent == notes and not finished["reused_note"]
    markdown = note.read_text(encoding="utf-8")
    opening, frontmatter, body = markdown.split("---\n", 2)
    assert not opening
    properties = {
        key: json.loads(value)
        for key, value in (line.split(": ", 1) for line in frontmatter.splitlines())
    }
    assert {
        key: properties[key]
        for key in (
            "episode_id",
            "transcript_id",
            "task_id",
            "transcript_hash",
            "summary_language",
        )
    } == dict(
        episode_id=source["episode_id"],
        transcript_id=source["transcript_id"],
        task_id=task_id,
        transcript_hash=hashlib.sha256(original).hexdigest(),
        summary_language="zh-TW",
    )
    sections = dict(re.findall(r"^## ([^\n]+)\n\n(.*?)(?=^## |\Z)", body, re.M | re.S))
    citations = [f"{text} [[#^seg-{i}|來源 {i}]]" for i, text in enumerate(EXCERPTS, 1)]
    for heading in ("TL;DR", "執行摘要", "詳細摘要", "核心觀點", "引文"):
        assert html.unescape(sections[heading]).strip().split("\n\n") == citations
    links = re.findall(r"\[\[#\^(seg-\d+)\|來源 \d+\]\]", body)
    blocks = re.findall(r"^(.+) \^(seg-\d+)$", body, re.M)
    assert set(links) == {anchor for _, anchor in blocks} == {"seg-1", "seg-2"}
    # The exporter entity-escapes literal punctuation (including the segment ID's hyphen).
    assert [(html.unescape(text), anchor) for text, anchor in blocks] == [
        (f"00:00:{start:02d}.000–00:00:{end:02d}.000 · {segment_id} · {raw}", f"seg-{index}")
        for index, (start, end, segment_id, raw) in enumerate(
            zip((0, 20), (20, 21), ids, RAW_TEXTS, strict=True), 1
        )
    ]
    edited = markdown + "我的手寫筆記\n"
    note.write_text(edited, encoding="utf-8")
    assert json.loads(_call(*export)) == {"path": str(note), "reused": True}
    reused = json.loads(_call(*resume, "--prepare-next", *destination))
    assert reused["next"] == "export" and reused["note"] == str(note) and reused["reused_note"]
    assert fake.calls == int(route != "manual")
    assert note.read_text(encoding="utf-8") == edited and list(notes.iterdir()) == [note]
    assert transcript.read_bytes() == original and audio.read_bytes() == audio_bytes
    assert asr.windows == 2 and (initial.calls, resumed.calls) == (1, 1)
