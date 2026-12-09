"""Offline file-to-transcript tests using real FFmpeg and an injected backend."""

import hashlib
import json
import stat
import wave
from collections.abc import Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.cli as cli
import autopodcast.speech.transcription as transcription
from autopodcast.media.audio import AudioError
from autopodcast.speech.asr import ASRBackendError, ASRResultError, ASRSegment
from autopodcast.speech.transcript import Transcript
from autopodcast.speech.transcription import TranscriptionOutputError, transcribe_file


class FakeBackend:
    model_id = "fake-model"

    def __init__(self) -> None:
        self.calls: list[bytes] = []

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        self.calls.append(pcm)
        return [ASRSegment(0, 100, "今天 AI & podcast")]


def make_audio(path: Path) -> None:
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(bytes(3200))


def test_cli_transcribes_synthetic_audio_without_printing_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "sample.wav"
    make_audio(source)
    output = tmp_path / "transcript.json"
    backend = FakeBackend()
    monkeypatch.setattr(cli, "XASRBackend", lambda _: backend)
    args = [
        "transcribe",
        str(source),
        "--model-dir",
        str(tmp_path),
        "--output",
        str(output),
        "--data-dir",
        str(tmp_path / "data"),
    ]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert summary["audio_sha256"] == digest
    assert summary["segments"] == 1 and not summary["reused_audio"]
    assert "今天" not in result.output
    transcript = Transcript.model_validate_json(output.read_text(encoding="utf-8"))
    assert transcript.episode_id == f"sha256:{digest}"
    assert transcript.transcript_id == summary["transcript_id"]
    assert transcript.asr_model == "fake-model"
    assert [(x.start_ms, x.end_ms, x.raw_text) for x in transcript.segments] == [
        (0, 100, "今天 AI & podcast")
    ]
    assert all(x.words == [] and x.cleaned_text is None for x in transcript.segments)
    assert len(backend.calls) == 1 and len(backend.calls[0]) == 3200
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert (tmp_path / "data" / "audio" / digest).read_bytes() == source.read_bytes()
    assert "今天" in output.read_text(encoding="utf-8")

    output2 = tmp_path / "transcript-2.json"
    args[args.index(str(output))] = str(output2)
    second = CliRunner().invoke(cli.app, args)
    assert second.exit_code == 0, second.output
    summary2 = json.loads(second.stdout)
    assert summary2["reused_audio"]
    assert summary2["transcript_id"] != summary["transcript_id"]
    assert Transcript.model_validate_json(output2.read_text()).segments == transcript.segments


def test_existing_output_rejected_before_loading_model_or_ingesting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, output = tmp_path / "sample.wav", tmp_path / "output.json"
    make_audio(source)
    output.write_text("do not overwrite", encoding="utf-8")

    def unexpected(_: Path) -> FakeBackend:
        raise AssertionError("backend should not be initialized")

    monkeypatch.setattr(cli, "XASRBackend", unexpected)
    result = CliRunner().invoke(
        cli.app,
        [
            "transcribe",
            str(source),
            "--model-dir",
            str(tmp_path),
            "--output",
            str(output),
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert output.read_text() == "do not overwrite"
    assert not (tmp_path / "data").exists()


def test_broken_symlink_output_is_never_replaced(tmp_path: Path) -> None:
    output = tmp_path / "output.json"
    output.symlink_to(tmp_path / "missing")
    with pytest.raises(TranscriptionOutputError, match="already exists"):
        transcribe_file(tmp_path / "missing.wav", output, tmp_path / "data", FakeBackend())
    assert output.is_symlink()


def test_bad_audio_preserves_ingested_copy_but_publishes_no_transcript(tmp_path: Path) -> None:
    source = tmp_path / "bad.wav"
    source.write_bytes(b"not audio")
    backend = FakeBackend()
    output = tmp_path / "output.json"
    with pytest.raises(AudioError):
        transcribe_file(source, output, tmp_path / "data", backend)
    assert not output.exists() and not backend.calls
    assert (tmp_path / "data" / "audio" / hashlib.sha256(b"not audio").hexdigest()).exists()


def test_backend_failure_publishes_no_partial_transcript(tmp_path: Path) -> None:
    class BadBackend(FakeBackend):
        def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
            raise RuntimeError("private transcript")

    source, output = tmp_path / "sample.wav", tmp_path / "output.json"
    make_audio(source)
    with pytest.raises(ASRBackendError, match="ASR backend failed") as err:
        transcribe_file(source, output, tmp_path / "data", BadBackend())
    assert "private transcript" not in str(err.value)
    assert not output.exists()


def test_invalid_backend_result_is_not_published(tmp_path: Path) -> None:
    class InvalidBackend(FakeBackend):
        def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
            return [ASRSegment(0, 101, "invalid")]

    source, output = tmp_path / "sample.wav", tmp_path / "output.json"
    make_audio(source)
    with pytest.raises(ASRResultError):
        transcribe_file(source, output, tmp_path / "data", InvalidBackend())
    assert not output.exists()


def test_atomic_publication_does_not_replace_concurrent_output(tmp_path: Path) -> None:
    output = tmp_path / "result.json"
    output.write_text("another writer", encoding="utf-8")
    transcript = Transcript(
        schema_version="1.0", episode_id="ep", transcript_id="tr", asr_model="fake", segments=[]
    )
    with pytest.raises(TranscriptionOutputError, match="already exists"):
        transcription._publish(output, transcript)
    assert output.read_text() == "another writer"
    assert list(tmp_path.iterdir()) == [output]
