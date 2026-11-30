"""Synthetic restart tests; no model or private media required."""

import multiprocessing
import os
import sqlite3
import wave
from collections.abc import Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.cli as cli
from autopodcast.asr import ASRResultError, ASRSegment
from autopodcast.checkpoint import Checkpoint, CheckpointError
from autopodcast.transcription import transcribe_file_with_info


class Backend:
    model_id = "fake"
    checkpoint_key = "fake-v1"

    def __init__(self, crash: bool = False) -> None:
        self.calls = 0
        self.crash = crash

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        self.calls += 1
        if self.crash and self.calls == 2:
            os._exit(73)
        return [ASRSegment(0, len(pcm) // 32, "synthetic speech")]


def make_wav(path: Path, value: int = 0) -> None:
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        f.writeframes(bytes([value, 0]) * 16000 * 45)


def invoke(source: Path, output: Path, data: Path, checkpoint: Path, backend: Backend) -> None:
    transcribe_file_with_info(source, output, data, backend, checkpoint_path=checkpoint)


def interrupted(source: Path, output: Path, data: Path, checkpoint: Path) -> None:
    invoke(source, output, data, checkpoint, Backend(crash=True))


def test_cli_accepts_checkpoint_and_reuses_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.wav"
    make_wav(source)
    checkpoint = tmp_path / "checkpoint.sqlite3"
    backend = Backend()
    monkeypatch.setattr(cli, "XASRBackend", lambda _: backend)
    args = [
        "transcribe",
        str(source),
        "--model-dir",
        str(tmp_path),
        "--data-dir",
        str(tmp_path / "data"),
        "--checkpoint",
        str(checkpoint),
        "--output",
        str(tmp_path / "one.json"),
    ]
    first = CliRunner().invoke(cli.app, args)
    assert first.exit_code == 0, first.output
    assert backend.calls == 3
    args[-1] = str(tmp_path / "two.json")
    second = CliRunner().invoke(cli.app, args)
    assert second.exit_code == 0, second.output
    assert backend.calls == 3


def test_killed_process_resumes_completed_window(tmp_path: Path) -> None:
    source, output = tmp_path / "source.wav", tmp_path / "resume.json"
    data, checkpoint = tmp_path / "data", tmp_path / "checkpoint.sqlite3"
    make_wav(source)
    proc = multiprocessing.get_context("fork").Process(
        target=interrupted, args=(source, output, data, checkpoint)
    )
    proc.start()
    proc.join(30)
    assert proc.exitcode == 73
    assert not output.exists()
    with sqlite3.connect(checkpoint) as db:
        assert db.execute("SELECT count(*) FROM windows").fetchone() == (1,)
    resumed = Backend()
    invoke(source, output, data, checkpoint, resumed)
    assert resumed.calls == 2
    from autopodcast.transcript import Transcript

    a = Transcript.model_validate_json(output.read_bytes())
    clean = tmp_path / "clean.json"
    reference = Backend()
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    invoke(source, clean, data, clean_dir / "checkpoint.sqlite3", reference)
    b = Transcript.model_validate_json(clean.read_bytes())
    assert reference.calls == 3
    assert a.segments == b.segments and a.episode_id == b.episode_id


def test_rejects_changed_source_backend_and_pcm(tmp_path: Path) -> None:
    source, output = tmp_path / "source.wav", tmp_path / "result.json"
    data, checkpoint = tmp_path / "data", tmp_path / "checkpoint.sqlite3"
    make_wav(source)
    invoke(source, output, data, checkpoint, Backend())
    output.unlink()
    backend = Backend()
    backend.checkpoint_key = "fake-v2"
    with pytest.raises(CheckpointError, match="do not match"):
        invoke(source, output, data, checkpoint, backend)
    assert backend.calls == 0 and not output.exists()
    make_wav(source, 1)
    with pytest.raises(CheckpointError, match="do not match"):
        invoke(source, output, data, checkpoint, Backend())
    assert not output.exists()
    make_wav(source)
    with sqlite3.connect(checkpoint) as db:
        db.execute("UPDATE windows SET pcm_hash = ? WHERE idx = 0", ("0" * 64,))
    with pytest.raises(CheckpointError, match="PCM"):
        invoke(source, output, data, checkpoint, Backend())
    assert not output.exists()


@pytest.mark.parametrize("suffix", ["", ".lock", "-journal", "-wal", "-shm"])
@pytest.mark.parametrize("which", ["source", "output"])
def test_sidecars_cannot_alias_input_or_output(tmp_path: Path, suffix: str, which: str) -> None:
    checkpoint = tmp_path / "checkpoint.sqlite3"
    candidate = Path(str(checkpoint) + suffix)
    source = candidate if which == "source" else tmp_path / "audio.wav"
    output = candidate if which == "output" else tmp_path / "result.json"
    make_wav(source)
    before = source.read_bytes()
    with pytest.raises(CheckpointError, match="conflicts"):
        invoke(source, output, tmp_path / "data", checkpoint, Backend())
    assert source.read_bytes() == before and not output.exists()


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_new_checkpoint_refuses_occupied_sidecars(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "checkpoint.sqlite3"
    sidecar = Path(str(path) + suffix)
    sidecar.write_bytes(b"unrelated data")
    with pytest.raises(CheckpointError, match="occupied"):
        Checkpoint(path, "a" * 64, "key")
    assert sidecar.read_bytes() == b"unrelated data" and not path.exists()


def test_existing_checkpoint_requires_private_permissions(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.sqlite3"
    path.touch(mode=0o644)
    path.chmod(0o644)
    with pytest.raises(CheckpointError, match="permissions"):
        Checkpoint(path, "a" * 64, "key")
    assert path.read_bytes() == b""


def test_large_escaped_window_can_be_resumed(tmp_path: Path) -> None:
    class LargeBackend(Backend):
        def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
            self.calls += 1
            return [ASRSegment(0, 1, "\x00" * 100_000) for _ in range(10)]

    source = tmp_path / "source.wav"
    make_wav(source)
    backend = LargeBackend()
    output, path = tmp_path / "output.json", tmp_path / "checkpoint.sqlite3"
    with pytest.raises(ASRResultError, match="too much text"):
        invoke(source, output, tmp_path / "data", path, backend)
    # One accepted window has a JSON representation over 5 MiB; it can be read on restart.
    assert backend.calls == 2
    second = LargeBackend()
    with pytest.raises(ASRResultError, match="too much text"):
        invoke(source, output, tmp_path / "data", path, second)
    assert second.calls == 0 and not output.exists()


def test_output_cannot_collide_with_content_addressed_audio(tmp_path: Path) -> None:
    import hashlib

    source = tmp_path / "source.wav"
    make_wav(source)
    data = tmp_path / "data"
    (data / "audio").mkdir(parents=True)
    output = data / "audio" / hashlib.sha256(source.read_bytes()).hexdigest()
    from autopodcast.transcription import TranscriptionOutputError

    with pytest.raises(TranscriptionOutputError, match="audio storage"):
        invoke(source, output, data, tmp_path / "checkpoint.sqlite3", Backend())
    assert not output.exists()


def test_hardlinked_checkpoint_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.sqlite3"
    first = Checkpoint(path, "a" * 64, "key")
    try:
        alias_dir = tmp_path / "alias"
        alias_dir.mkdir()
        alias = alias_dir / "checkpoint.sqlite3"
        os.link(path, alias)
        with pytest.raises(CheckpointError, match="hardlinks"):
            Checkpoint(alias, "a" * 64, "key")
    finally:
        first.close()


def test_missing_identity_with_existing_windows_is_rejected(tmp_path: Path) -> None:
    source, output = tmp_path / "source.wav", tmp_path / "output.json"
    path, data = tmp_path / "checkpoint.sqlite3", tmp_path / "data"
    make_wav(source)
    invoke(source, output, data, path, Backend())
    output.unlink()
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM identity")
    changed = Backend()
    changed.checkpoint_key = "fake-v2"
    with pytest.raises(CheckpointError, match="identity is missing"):
        invoke(source, output, data, path, changed)
    assert changed.calls == 0 and not output.exists()


def test_lock_is_exclusive_and_missing_window_fails(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.sqlite3"
    first = Checkpoint(path, "a" * 64, "key")
    try:
        with pytest.raises(CheckpointError, match="already in use"):
            Checkpoint(path, "a" * 64, "key")
    finally:
        first.close()
    source, output = tmp_path / "source.wav", tmp_path / "output.json"
    make_wav(source)
    path.unlink()
    invoke(source, output, tmp_path / "data", path, Backend())
    output.unlink()
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM windows WHERE idx = 0")
    with pytest.raises(CheckpointError, match="missing windows"):
        invoke(source, output, tmp_path / "data", path, Backend())
    assert not output.exists()
