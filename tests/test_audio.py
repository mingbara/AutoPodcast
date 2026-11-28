"""Offline tests of the real FFmpeg decoding boundary with synthetic inputs."""

import os
import select
import signal
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import pytest

from autopodcast.audio import AudioError, decode_pcm

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux audio decoder")


@pytest.fixture
def synthetic_audio(tmp_path: Path) -> Path:
    path = tmp_path / "audio with spaces.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(b"\x00\x00\x00\x00" * 1600)
    return path


def test_decode_mono_16khz_preserves_silence_and_duration(synthetic_audio: Path) -> None:
    pcm = decode_pcm(synthetic_audio)
    assert len(pcm) == 6400  # 0.2 seconds, 16 kHz, 16-bit mono
    assert pcm == bytes(len(pcm))


def test_decode_preserves_non_silent_audio(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x20" * 1600)
    assert decode_pcm(path) == b"\x00\x20" * 1600


def test_reject_invalid_media(tmp_path: Path) -> None:
    path = tmp_path / "bad.wav"
    path.write_bytes(b"not audio")
    with pytest.raises(AudioError, match="decoding failed"):
        decode_pcm(path)


def test_reject_truncated_wav_after_valid_samples(tmp_path: Path, synthetic_audio: Path) -> None:
    truncated = tmp_path / "truncated.wav"
    truncated.write_bytes(synthetic_audio.read_bytes()[:-1000])
    with pytest.raises(AudioError, match="decoding failed"):
        decode_pcm(truncated)


def test_aligned_wav_truncation_can_be_accepted(tmp_path: Path, synthetic_audio: Path) -> None:
    # Characterize the pinned FFmpeg: an aligned premature EOF may look successful.
    truncated = tmp_path / "aligned.wav"
    truncated.write_bytes(synthetic_audio.read_bytes()[: 44 + 4096])
    assert len(decode_pcm(truncated)) == 4096


def test_reject_unsupported_platform(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        with pytest.raises(AudioError, match="requires Linux"):
            decode_pcm(synthetic_audio)


def test_input_and_output_limits(synthetic_audio: Path) -> None:
    with pytest.raises(AudioError, match="input limit"):
        decode_pcm(synthetic_audio, max_input_bytes=10)
    with pytest.raises(AudioError, match="output limit"):
        decode_pcm(synthetic_audio, max_output_bytes=6399)
    assert len(decode_pcm(synthetic_audio, max_output_bytes=6400)) == 6400


def test_reject_symlink_empty_file_and_fifo(tmp_path: Path, synthetic_audio: Path) -> None:
    link = tmp_path / "link.wav"
    link.symlink_to(synthetic_audio)
    empty = tmp_path / "empty"
    empty.touch()
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for path in (link, empty, fifo, tmp_path / "missing", tmp_path):
        with pytest.raises(AudioError):
            decode_pcm(path)


@pytest.mark.parametrize(
    "options",
    [
        {"max_input_bytes": 0},
        {"max_output_bytes": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": 1e100},
        {"timeout_seconds": 10**1000},
    ],
)
def test_reject_invalid_limits(synthetic_audio: Path, options: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="limits"):
        decode_pcm(synthetic_audio, **options)  # type: ignore[arg-type]


@pytest.mark.parametrize("disposition", ["ignore", "handler"])
def test_reject_nondefault_sigchld_before_starting_decoder(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch, disposition: str
) -> None:
    def handler(signum: int, frame: object) -> None:
        pass

    def fail_start(*args: object, **kwargs: object) -> None:
        pytest.fail("FFmpeg must not start with a nondefault SIGCHLD handler")

    previous = signal.getsignal(signal.SIGCHLD)
    monkeypatch.setattr("autopodcast.audio.subprocess.Popen", fail_start)
    try:
        signal.signal(signal.SIGCHLD, signal.SIG_IGN if disposition == "ignore" else handler)
        with pytest.raises(AudioError, match="SIGCHLD"):
            decode_pcm(synthetic_audio)
    finally:
        signal.signal(signal.SIGCHLD, previous)


def test_lost_child_status_never_signals_process_group(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing_child(*args: object) -> None:
        raise ChildProcessError

    def fail_kill(*args: object) -> None:
        pytest.fail("Cannot signal a group whose leader has already been reaped")

    monkeypatch.setattr(os, "waitid", missing_child)
    monkeypatch.setattr(os, "killpg", fail_kill)
    with pytest.raises(AudioError, match="child status"):
        decode_pcm(synthetic_audio)


def test_success_cleanup_signals_group_before_reaping_leader(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killpg = os.killpg
    observed = []

    def check_group(pgid: int, sig: int) -> None:
        status = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        assert status is not None
        observed.append(status.si_pid)
        killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", check_group)
    assert len(decode_pcm(synthetic_audio)) == 6400
    assert len(observed) == 1


def test_timeout_kills_unresponsive_decoder(
    tmp_path: Path, synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n", encoding="utf-8")
    ffmpeg.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(AudioError, match="timed out"):
        decode_pcm(synthetic_audio, timeout_seconds=0.1)


def test_timeout_kills_group_after_leader_exits(
    tmp_path: Path, synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pipe tracks descendant lifetime without relying on a reusable numeric PID.
    control_read, control_write = os.pipe()
    alive_read, alive_write = os.pipe()
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text(
        f"#!{sys.executable}\n"
        "import os\n"
        "r, w = os.pipe()\n"
        "if os.fork():\n"
        "    os.close(w)\n"
        f"    os.close({control_read})\n"
        f"    os.close({alive_write})\n"
        "    os.read(r, 1)\n"
        "    os._exit(0)\n"
        "os.close(r)\n"
        f"os.write({alive_write}, b'R')\n"
        "os.write(w, b'1')\n"
        f"os.read({control_read}, 1)\n",
        encoding="utf-8",
    )
    ffmpeg.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    real_popen = subprocess.Popen
    real_killpg = os.killpg
    observed: list[bool] = []
    poller = select.poll()
    poller.register(alive_read, select.POLLIN | select.POLLHUP)

    def start(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        nonlocal control_read, alive_write
        kwargs["pass_fds"] = (control_read, alive_write)
        process = real_popen(*args, **kwargs)
        os.close(control_read)
        os.close(alive_write)
        control_read = alive_write = -1
        return process

    def capture_child_before_kill(pgid: int, sig: int) -> None:
        try:
            leader = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            assert leader is not None and leader.si_code == os.CLD_EXITED
            assert os.read(alive_read, 1) == b"R"
            assert not poller.poll(0), "Descendant exited before group termination"
            observed.append(True)
        finally:
            real_killpg(pgid, sig)

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(os, "killpg", capture_child_before_kill)
    try:
        with pytest.raises(AudioError, match="timed out"):
            decode_pcm(synthetic_audio, timeout_seconds=1)
        assert observed == [True]
        assert poller.poll(1000), "Decoder descendant survived process-group termination"
        assert os.read(alive_read, 1) == b""
    finally:
        # Closing the control pipe safely releases a descendant even if signaling fails.
        os.close(control_write)
        os.close(alive_read)
        if control_read != -1:
            os.close(control_read)
        if alive_write != -1:
            os.close(alive_write)


def test_playlist_cannot_read_a_second_local_file(tmp_path: Path, synthetic_audio: Path) -> None:
    playlist = tmp_path / "playlist.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXTINF:0.2,\n{synthetic_audio}\n#EXT-X-ENDLIST\n")
    with pytest.raises(AudioError, match="decoding failed"):
        decode_pcm(playlist)
