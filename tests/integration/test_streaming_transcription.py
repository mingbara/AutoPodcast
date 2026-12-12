"""Bounded streaming PCM and long-file transcription with synthetic audio."""

import struct
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

import autopodcast.media.audio as audio
import autopodcast.speech.transcription as transcription
from autopodcast.media.audio import AudioError, decode_pcm, decode_pcm_chunks
from autopodcast.speech.asr import ASRBackendError, ASRResultError, ASRSegment
from autopodcast.speech.transcript import Transcript
from autopodcast.speech.transcription import transcribe_file


def sparse_wav(path: Path, pcm_bytes: int) -> None:
    """Create a valid mono 16 kHz PCM WAV with sparse, zero-filled samples."""
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + pcm_bytes,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        pcm_bytes,
    )
    with path.open("wb") as stream:
        stream.write(header)
        stream.truncate(len(header) + pcm_bytes)


class WindowBackend:
    model_id = "fake-window-model"

    def __init__(self) -> None:
        self.calls = 0
        self.max_bytes = 0
        self.total_bytes = 0

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        self.calls += 1
        self.max_bytes = max(self.max_bytes, len(pcm))
        self.total_bytes += len(pcm)
        return [ASRSegment(0, len(pcm) // 32, f"window {self.calls}")]


def test_chunk_decoder_matches_whole_decoder_for_non_multiple_tail(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    sparse_wav(path, 10176)  # Three 100 ms windows plus an 18 ms tail.
    chunks: list[bytes] = []
    decode_pcm_chunks(path, chunks.append, chunk_bytes=3200)
    assert [len(chunk) for chunk in chunks] == [3200, 3200, 3200, 576]
    assert b"".join(chunks) == decode_pcm(path)


def test_streaming_enforces_total_limit_after_earlier_callback(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    sparse_wav(path, 128000)
    chunks: list[bytes] = []
    with pytest.raises(AudioError, match="output limit"):
        decode_pcm_chunks(path, chunks.append, chunk_bytes=3200, max_output_bytes=68736)
    assert 1 <= len(chunks) <= 21
    assert all(len(chunk) == 3200 for chunk in chunks)


def test_callback_failure_cleans_up_decoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audio.wav"
    sparse_wav(path, 12800)
    cleaned: list[int] = []
    real_cleanup = audio._cleanup

    def cleanup(process: subprocess.Popen[bytes]) -> None:
        real_cleanup(process)
        cleaned.append(process.pid)

    def fail(pcm: bytes) -> None:
        raise RuntimeError("callback failure")

    monkeypatch.setattr(audio, "_cleanup", cleanup)
    with pytest.raises(RuntimeError, match="callback failure"):
        decode_pcm_chunks(path, fail, chunk_bytes=3200)
    assert len(cleaned) == 2  # ffprobe and then the interrupted FFmpeg process
    assert cleaned[0] != cleaned[1]


@pytest.mark.parametrize("chunk_bytes", [3200, 6400])
def test_stream_timeout_includes_callback_time(tmp_path: Path, chunk_bytes: int) -> None:
    path = tmp_path / "audio.wav"
    sparse_wav(path, 3200)

    def slow(_: bytes) -> None:
        time.sleep(0.5)

    with pytest.raises(AudioError, match="timed out"):
        decode_pcm_chunks(path, slow, chunk_bytes=chunk_bytes, timeout_seconds=0.3)


def test_callback_oserror_is_not_misreported_as_audio_io(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    sparse_wav(path, 6400)
    failure = OSError("callback failure")

    def fail(_: bytes) -> None:
        raise failure

    with pytest.raises(OSError) as error:
        decode_pcm_chunks(path, fail, chunk_bytes=3200)
    assert error.value is failure


@pytest.mark.parametrize("size", [0, 1, 31, 33, 64 * 1024 * 1024 + 32, True])
def test_stream_rejects_bad_chunk_sizes_before_starting_ffmpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        pytest.fail("FFmpeg must not be started for invalid window size")

    monkeypatch.setattr(subprocess, "Popen", fail)
    with pytest.raises(ValueError, match="Chunk size"):
        decode_pcm_chunks(tmp_path / "not-needed", lambda _: None, chunk_bytes=size)


def test_cli_transcribes_pcm_larger_than_original_64mib_limit(tmp_path: Path) -> None:
    source = tmp_path / "long.wav"
    pcm_bytes = 64 * 1024 * 1024 + 32000
    sparse_wav(source, pcm_bytes)
    backend = WindowBackend()
    output = tmp_path / "long.json"
    _, transcript = transcribe_file(source, output, tmp_path / "data", backend)
    assert backend.total_bytes == pcm_bytes
    assert backend.max_bytes <= 20 * 32000
    assert backend.calls == 1 + (pcm_bytes - 1) // (20 * 32000)
    assert len(transcript.segments) == backend.calls
    assert [s.id for s in transcript.segments] == [
        f"segment-{index + 1}" for index in range(backend.calls)
    ]
    assert all(s.start_ms == index * 20000 for index, s in enumerate(transcript.segments))
    assert transcript.segments[-1].end_ms == pcm_bytes // 32
    assert Transcript.model_validate_json(output.read_text(encoding="utf-8")) == transcript


def test_late_decoder_failure_does_not_publish_partial_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input.wav"
    sparse_wav(source, 3200)
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write(bytes(640000))\n"
        "sys.stdout.buffer.flush()\nsys.exit(1)\n",
        encoding="utf-8",
    )
    ffmpeg.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(audio, "_probe_duration", lambda *args: None)
    backend = WindowBackend()
    output = tmp_path / "output.json"
    with pytest.raises(AudioError, match="decoding failed"):
        transcribe_file(source, output, tmp_path / "data", backend)
    assert backend.calls == 1
    assert not output.exists()


@pytest.mark.parametrize("limit", ["segments", "characters"])
def test_global_result_limits_apply_across_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    source = tmp_path / "audio.wav"
    sparse_wav(source, 21 * 32000)
    if limit == "segments":
        monkeypatch.setattr(transcription, "MAX_SEGMENTS", 1)
    else:
        monkeypatch.setattr(transcription, "MAX_TRANSCRIPT_CHARS", 10)
    output = tmp_path / "output.json"
    with pytest.raises(ASRResultError):
        transcribe_file(source, output, tmp_path / "data", WindowBackend())
    assert not output.exists()


def test_backend_model_change_is_not_published(tmp_path: Path) -> None:
    class ChangingBackend(WindowBackend):
        def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
            result = super().transcribe(pcm)
            self.model_id = "different-model"
            return result

    source = tmp_path / "audio.wav"
    sparse_wav(source, 21 * 32000)
    output = tmp_path / "output.json"
    with pytest.raises(ASRBackendError, match="model changed"):
        transcribe_file(source, output, tmp_path / "data", ChangingBackend())
    assert not output.exists()
