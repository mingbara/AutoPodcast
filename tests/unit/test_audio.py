"""Offline tests of the real FFmpeg decoding boundary with synthetic inputs."""

import os
import select
import selectors
import signal
import subprocess
import sys
import time
import traceback
import wave
from pathlib import Path
from typing import Any, cast

import pytest

import autopodcast.media.audio as audio_module
from autopodcast.media.audio import AudioError, decode_pcm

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


@pytest.mark.parametrize("gap_at_start", [False, True])
def test_decode_preserves_timestamp_gap(tmp_path: Path, gap_at_start: bool) -> None:
    path = tmp_path / "timestamp-gap.mka"
    expression = "PTS+0.5/TB" if gap_at_start else r"PTS+gte(T\,0.5)*0.5/TB"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000:duration=1",
            "-af",
            f"asetpts={expression}",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        timeout=10,
    )
    pcm = decode_pcm(path)
    assert len(pcm) == 48000  # 1.5 seconds of 16 kHz mono s16le
    if gap_at_start:
        assert pcm[:16000] == bytes(16000)
        assert any(pcm[19200:28800])
    else:
        assert any(pcm[:6400])
        assert pcm[19200:28800] == bytes(9600)
        assert any(pcm[35200:41600])
    with pytest.raises(AudioError, match="output limit"):
        decode_pcm(path, max_output_bytes=32000)


@pytest.mark.parametrize(
    ("adjustment", "expected_bytes"),
    [("0.04", 33280), ("-0.25", 24000)],
)
def test_decode_compensates_short_gaps_and_overlaps(
    tmp_path: Path, adjustment: str, expected_bytes: int
) -> None:
    path = tmp_path / "adjusted.mka"
    source_args = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=437:sample_rate=16000:duration=1",
    ]
    subprocess.run(
        [
            *source_args,
            "-af",
            rf"asetpts=PTS+gte(T\,0.5)*({adjustment})/TB",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        timeout=10,
    )
    pcm = decode_pcm(path)
    assert len(pcm) == expected_bytes
    if adjustment == "0.04":
        assert pcm[16400:17600] == bytes(1200)
    else:
        original = tmp_path / "original.mka"
        subprocess.run([*source_args, "-c:a", "pcm_s16le", str(original)], check=True, timeout=10)
        baseline = decode_pcm(original)
        # The overlap starts at input frame 0.512 s; drop its first 0.25 s.
        assert pcm[:16384] == baseline[:16384]
        assert pcm[16384:] == baseline[24384:]
        assert pcm != baseline[: len(pcm)]


def test_timeout_begins_after_open(synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_open = os.open
    received: list[float] = []

    def slow_open(*args: Any, **kwargs: Any) -> int:
        time.sleep(0.03)
        return real_open(*args, **kwargs)

    def fake_decode(audio: Any, limit: int, timeout: float) -> bytes:
        received.append(timeout)
        return b"pcm"

    monkeypatch.setattr(os, "open", slow_open)
    monkeypatch.setattr(audio_module, "_decode", fake_decode)
    assert decode_pcm(synthetic_audio, timeout_seconds=0.01) == b"pcm"
    assert received == [0.01]


def test_selector_io_failure_is_audio_error(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_selector() -> None:
        raise OSError("private selector failure")

    monkeypatch.setattr(selectors, "DefaultSelector", fail_selector)
    with pytest.raises(AudioError) as error:
        decode_pcm(synthetic_audio)
    assert "private selector failure" not in "".join(traceback.format_exception(error.value))


@pytest.mark.parametrize("select_raises", [False, True])
def test_selector_close_preserves_primary_error(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch, select_raises: bool
) -> None:
    class FakeSelector:
        def register(self, fileobj: object, events: int) -> None:
            pass

        def select(self, timeout: float) -> list[object]:
            if select_raises:
                raise OSError("private selector detail")
            return []

        def close(self) -> None:
            raise OSError("private selector close detail")

    monkeypatch.setattr(selectors, "DefaultSelector", FakeSelector)
    expected = "Local audio I/O failed" if select_raises else "Audio decoding timed out"
    with pytest.raises(AudioError, match=expected) as error:
        decode_pcm(synthetic_audio)
    assert "FFmpeg selector cleanup failed" in error.value.__notes__
    assert all("private" not in note for note in error.value.__notes__)


def test_selector_close_failure_alone_is_annotated(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_selector = selectors.DefaultSelector

    class BrokenClose:
        def __init__(self) -> None:
            self.selector = real_selector()

        def register(self, fileobj: Any, events: int) -> Any:
            return self.selector.register(fileobj, events)

        def select(self, timeout: float) -> list[Any]:
            return self.selector.select(timeout)

        def close(self) -> None:
            self.selector.close()
            raise OSError("private selector close detail")

    monkeypatch.setattr(selectors, "DefaultSelector", BrokenClose)
    with pytest.raises(AudioError, match="Local audio I/O failed") as error:
        decode_pcm(synthetic_audio)
    assert "FFmpeg selector cleanup failed" in error.value.__notes__
    assert "private selector close detail" not in "".join(traceback.format_exception(error.value))


def test_cleanup_io_failure_does_not_wait_for_live_decoder(
    tmp_path: Path, synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(2)\n", encoding="utf-8")
    ffmpeg.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    real_popen = subprocess.Popen[bytes]
    started: list[subprocess.Popen[bytes]] = []

    def start(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        process = real_popen(*args, **kwargs)
        started.append(process)
        return process

    def fail_waitid(*args: object) -> None:
        raise OSError("private wait failure")

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(os, "waitid", fail_waitid)
    before = time.monotonic()
    try:
        with pytest.raises(AudioError, match="decoding timed out") as error:
            decode_pcm(synthetic_audio, timeout_seconds=0.05)
        assert time.monotonic() - before < 1.5
        assert "private wait failure" not in str(error.value)
        assert any("cleanup failed" in note for note in error.value.__notes__)
    finally:
        for process in started:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)


def test_cleanup_preserves_first_failure_and_notes_later_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeStdout:
        def close(self) -> None:
            raise OSError("private close failure")

    class FakeProcess:
        pid = 123
        stdout = FakeStdout()
        wait_timeouts: list[int] = []

        def wait(self, timeout: int) -> int:
            self.wait_timeouts.append(timeout)
            raise OSError("private wait failure")

    def fail_waitid(*args: object) -> None:
        raise OSError("private group failure")

    monkeypatch.setattr(os, "waitid", fail_waitid)
    process = FakeProcess()
    with pytest.raises(OSError, match="private group failure") as error:
        audio_module._cleanup(cast(subprocess.Popen[bytes], process))
    assert process.wait_timeouts == [0]
    assert error.value.__notes__ == [
        "FFmpeg process-group cleanup failed",
        "FFmpeg stdout cleanup failed",
        "FFmpeg child wait failed",
    ]


def test_primary_io_error_retains_sanitized_cleanup_details(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeStdout:
        def close(self) -> None:
            raise OSError("private stdout detail")

    class FakeProcess:
        pid = 123
        stdout = FakeStdout()

        def wait(self, timeout: int) -> int:
            raise OSError("private child detail")

    def fail_selector() -> None:
        raise OSError("private selector detail")

    def fail_waitid(*args: object) -> None:
        raise OSError("private group detail")

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(selectors, "DefaultSelector", fail_selector)
    monkeypatch.setattr(os, "waitid", fail_waitid)
    with pytest.raises(AudioError, match="Local audio I/O failed") as error:
        decode_pcm(synthetic_audio)
    assert error.value.__notes__ == [
        "FFmpeg cleanup failed; external supervision may be required",
        "FFmpeg process-group cleanup failed",
        "FFmpeg stdout cleanup failed",
        "FFmpeg child wait failed",
    ]
    assert all("private" not in note for note in error.value.__notes__)


def test_wrapped_io_error_preserves_file_cleanup_note(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_close = os.close
    opened: list[int] = []

    def fail_fstat(fd: int) -> None:
        opened.append(fd)
        raise OSError("private metadata failure")

    def fail_close(fd: int) -> None:
        real_close(fd)
        if fd in opened:
            raise OSError("private close failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", fail_fstat)
        patch.setattr(os, "close", fail_close)
        with pytest.raises(AudioError, match="Local audio I/O failed") as error:
            decode_pcm(synthetic_audio)
    assert error.value.__notes__ == ["Audio file cleanup failed"]
    assert "private" not in str(error.value)


def test_file_cleanup_failure_not_hidden_by_callers_exception(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_close = os.close
    opened: list[int] = []

    def fake_decode(fd: int, limit: int, timeout: float) -> bytes:
        opened.append(fd)
        return b"pcm"

    def fail_close(fd: int) -> None:
        real_close(fd)
        if fd in opened:
            raise OSError("private close detail")

    with monkeypatch.context() as patch:
        patch.setattr(audio_module, "_decode", fake_decode)
        patch.setattr(os, "close", fail_close)
        try:
            raise ValueError("unrelated caller error")
        except ValueError as caller_error:
            with pytest.raises(AudioError, match="Local audio I/O failed") as error:
                decode_pcm(synthetic_audio)
            assert error.value.__notes__ == ["Audio file cleanup failed"]
            assert not getattr(caller_error, "__notes__", [])


def test_decoder_cleanup_failure_not_hidden_by_callers_exception(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_cleanup = audio_module._cleanup

    def fail_cleanup(process: subprocess.Popen[bytes]) -> None:
        real_cleanup(process)
        raise OSError("private cleanup detail")

    monkeypatch.setattr(audio_module, "_cleanup", fail_cleanup)
    try:
        raise ValueError("unrelated caller error")
    except ValueError as caller_error:
        with pytest.raises(AudioError, match="Local audio I/O failed"):
            decode_pcm(synthetic_audio)
        assert not getattr(caller_error, "__notes__", [])


def test_close_failure_preserves_prior_decode_error(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_close = os.close
    opened: list[int] = []

    def fake_decode(source: int, limit: int, timeout: float) -> bytes:
        opened.append(source)
        raise AudioError("primary decode failure")

    def failing_close(fd: int) -> None:
        real_close(fd)
        if fd in opened:
            raise OSError("private close failure")

    with monkeypatch.context() as patch:
        patch.setattr(audio_module, "_decode", fake_decode)
        patch.setattr(os, "close", failing_close)
        with pytest.raises(AudioError, match="primary decode failure") as error:
            decode_pcm(synthetic_audio)
    assert "private close failure" not in str(error.value)
    assert any("cleanup failed" in note for note in error.value.__notes__)


def test_decode_does_not_create_a_file_object(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_fdopen(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A redundant file object could mask a decoding failure")

    def fake_decode(source: int, limit: int, timeout: float) -> bytes:
        assert os.fstat(source).st_size > 0
        return b"pcm"

    with monkeypatch.context() as patch:
        patch.setattr(os, "fdopen", fail_fdopen)
        patch.setattr(audio_module, "_decode", fake_decode)
        assert decode_pcm(synthetic_audio) == b"pcm"


def test_fstat_io_failure_is_audio_error(
    synthetic_audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_fstat(fd: int) -> None:
        raise OSError("private metadata failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", fail_fstat)
        with pytest.raises(AudioError) as error:
            decode_pcm(synthetic_audio)
    assert "private metadata failure" not in "".join(traceback.format_exception(error.value))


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
    real_popen = subprocess.Popen[bytes]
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
