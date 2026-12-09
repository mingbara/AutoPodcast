"""Synthetic media regressions for seekability and metadata duration checks."""

import json
import subprocess
import sys
import time
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.cli as cli
import autopodcast.media.audio as audio
from autopodcast.media.audio import AudioError, decode_pcm, decode_pcm_chunks
from autopodcast.speech.asr import ASRSegment
from autopodcast.speech.transcript import Transcript
from autopodcast.speech.transcription import transcribe_file

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux audio decoder")


class FakeBackend:
    model_id = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        self.calls += 1
        return [ASRSegment(0, len(pcm) // 32, "synthetic speech")]


def make_audio(path: Path, duration: int, *codec: str) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=44100:duration={duration}",
            *codec,
            str(path),
        ],
        check=True,
        timeout=30,
    )


def test_truncated_mp3_does_not_publish_partial_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    full = tmp_path / "full.mp3"
    truncated = tmp_path / "truncated.mp3"
    make_audio(full, 24, "-c:a", "libmp3lame", "-b:a", "64k")
    original = full.read_bytes()
    truncated.write_bytes(original[: len(original) // 2])
    info = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "json",
            str(truncated),
        ],
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert float(json.loads(info.stdout)["streams"][0]["duration"]) > 23
    output = tmp_path / "bad.json"
    with pytest.raises(AudioError, match="shorter than its reported duration"):
        transcribe_file(truncated, output, tmp_path / "data", FakeBackend())
    assert not output.exists()
    monkeypatch.setattr(cli, "XASRBackend", lambda _: FakeBackend())
    cli_result = CliRunner().invoke(
        cli.app,
        [
            "transcribe",
            str(truncated),
            "--model-dir",
            str(tmp_path),
            "--output",
            str(output),
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    assert cli_result.exit_code == 1
    assert "shorter than its reported duration" in cli_result.output
    assert not output.exists()
    _, transcript = transcribe_file(full, tmp_path / "good.json", tmp_path / "data", FakeBackend())
    assert transcript.segments[-1].end_ms >= 23_000


@pytest.mark.parametrize(("duration", "numerator", "denominator"), [(3, 2, 3), (1, 1, 4)])
def test_short_mp3_truncation_never_publishes(
    tmp_path: Path, duration: int, numerator: int, denominator: int
) -> None:
    full = tmp_path / "full.mp3"
    short = tmp_path / "short.mp3"
    make_audio(full, duration, "-c:a", "libmp3lame", "-b:a", "64k")
    data = full.read_bytes()
    short.write_bytes(data[: len(data) * numerator // denominator])
    output = tmp_path / "result.json"
    with pytest.raises(AudioError):
        transcribe_file(short, output, tmp_path / "data", FakeBackend())
    assert not output.exists()


def test_truncation_after_first_window_never_publishes(tmp_path: Path) -> None:
    source = tmp_path / "full.mp3"
    truncated = tmp_path / "short.mp3"
    make_audio(source, 60, "-c:a", "libmp3lame", "-b:a", "64k")
    data = source.read_bytes()
    truncated.write_bytes(data[: len(data) // 2])
    backend = FakeBackend()
    output = tmp_path / "result.json"
    with pytest.raises(AudioError, match="shorter than its reported duration"):
        transcribe_file(truncated, output, tmp_path / "data", backend)
    assert backend.calls >= 1
    assert not output.exists()


def test_default_m4a_is_seekable_and_transcribes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "audio.m4a"
    make_audio(source, 3, "-c:a", "aac")
    result = decode_pcm(source)
    assert len(result) >= 3 * 32000
    output = tmp_path / "result.json"
    monkeypatch.setattr(cli, "XASRBackend", lambda _: FakeBackend())
    cli_result = CliRunner().invoke(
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
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.stdout)["duration_check"] == "checked"
    transcript = Transcript.model_validate_json(output.read_text(encoding="utf-8"))
    assert transcript.segments[-1].end_ms >= 3000


def test_missing_duration_is_explicitly_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "audio.m4a"
    make_audio(source, 1, "-c:a", "aac")
    monkeypatch.setattr(audio, "_probe_duration", lambda *args: None)
    monkeypatch.setattr(cli, "XASRBackend", lambda _: FakeBackend())
    output = tmp_path / "result.json"
    cli_result = CliRunner().invoke(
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
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.stdout)["duration_check"] == "unavailable"
    assert "completeness could not be checked" in caplog.text
    assert output.exists()


def test_duration_check_counts_all_pcm_not_only_final_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "audio.m4a"
    make_audio(source, 3, "-c:a", "aac")
    monkeypatch.setattr(audio, "_probe_duration", lambda *args: Decimal("3"))
    sizes: list[int] = []
    info = decode_pcm_chunks(source, lambda pcm: sizes.append(len(pcm)), chunk_bytes=3200)
    assert info.duration_checked
    assert info.decoded_bytes == sum(sizes)
    assert len(sizes) > 1


def test_successful_decoder_with_zero_pcm_does_not_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "audio.wav"
    make_audio(source, 1, "-c:a", "pcm_s16le")
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text(f"#!{sys.executable}\npass\n", encoding="utf-8")
    fake_ffmpeg.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(audio, "_probe_duration", lambda *args: Decimal("1"))
    output = tmp_path / "result.json"
    backend = FakeBackend()
    with pytest.raises(AudioError, match="decoding failed"):
        transcribe_file(source, output, tmp_path / "data", backend)
    assert not output.exists()
    assert backend.calls == 0


def test_probe_and_decoder_cannot_read_playlist_targets(tmp_path: Path) -> None:
    other = tmp_path / "other.wav"
    make_audio(other, 1, "-c:a", "pcm_s16le")
    playlist = tmp_path / "playlist.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXTINF:1,\n{other}\n#EXT-X-ENDLIST\n", encoding="utf-8")
    seen: list[bytes] = []
    with pytest.raises(AudioError):
        decode_pcm_chunks(playlist, seen.append)
    assert not seen


@pytest.mark.parametrize("duration", ["NaN", "Infinity", "-1", "0", "86401", "1e999999999999999"])
def test_invalid_reported_duration_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, duration: str
) -> None:
    source = tmp_path / "audio.wav"
    make_audio(source, 1, "-c:a", "pcm_s16le")
    fake_probe = tmp_path / "ffprobe"
    payload = json.dumps({"streams": [{"duration": duration}]})
    fake_probe.write_text(f"#!{sys.executable}\nprint({payload!r})\n", encoding="utf-8")
    fake_probe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    seen: list[bytes] = []
    with pytest.raises(AudioError, match="invalid data"):
        decode_pcm_chunks(source, seen.append)
    assert not seen


def test_probe_timeout_aborts_without_calling_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "audio.m4a"
    make_audio(source, 1, "-c:a", "aac")
    probe = tmp_path / "ffprobe"
    probe.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n", encoding="utf-8")
    probe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    calls: list[bytes] = []
    start = time.monotonic()
    with pytest.raises(AudioError, match="metadata inspection timed out"):
        decode_pcm_chunks(source, calls.append, timeout_seconds=0.2)
    assert time.monotonic() - start < 3
    assert not calls
