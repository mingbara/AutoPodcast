"""Bounded local decoding to the PCM format used by speech recognition."""

import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import BinaryIO


class AudioError(ValueError):
    """Audio could not be safely decoded under the requested limits."""


def decode_pcm(
    source: Path,
    *,
    max_input_bytes: int = 1024 * 1024 * 1024,
    max_output_bytes: int = 64 * 1024 * 1024,
    timeout_seconds: float = 300,
) -> bytes:
    """Decode a local regular file to 16 kHz mono signed 16-bit little-endian PCM.

    Output is held in memory. This limits Python's output buffer, not FFmpeg's
    internal memory or CPU usage; run untrusted media in an OS sandbox as well.
    Successful decoding does not establish input completeness or duration.
    The caller must leave SIGCHLD at its default disposition and flags and must
    not reap the decoder through another thread or a native signal handler.
    """
    if sys.platform != "linux":
        raise AudioError("Audio decoding currently requires Linux")
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise AudioError("Audio decoding requires the default SIGCHLD disposition")
    if (
        type(max_input_bytes) is not int
        or max_input_bytes <= 0
        or type(max_output_bytes) is not int
        or max_output_bytes <= 0
        or isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, int | float)
        or not 0 < timeout_seconds <= 86400
    ):
        raise ValueError("Audio limits must be positive and finite")

    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as exc:
        raise AudioError("Cannot open local audio file") from exc
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= max_input_bytes:
            raise AudioError("Audio must be a non-empty regular file within the input limit")
        with os.fdopen(fd, "rb", closefd=False) as audio:
            return _decode(audio, max_output_bytes, timeout_seconds)
    finally:
        os.close(fd)


def _decode(audio: BinaryIO, limit: int, timeout: float) -> bytes:
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-protocol_whitelist",
        "pipe",
        "-i",
        "pipe:0",
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        "-f",
        "s16le",
        "pipe:1",
    ]
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            command,
            stdin=audio,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise AudioError("Cannot start FFmpeg") from exc
    assert process.stdout is not None
    result = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise AudioError("Audio decoding timed out")
                chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(result)))
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > limit:
                    raise AudioError("Decoded audio exceeds the output limit")
        # Observe the leader without reaping it: its PID must remain reserved
        # until after group cleanup, so killpg cannot target a recycled group ID.
        while True:
            try:
                status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError as exc:
                raise AudioError("FFmpeg child status is unavailable") from exc
            if status is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AudioError("Audio decoding timed out")
            time.sleep(min(0.01, remaining))
        if (
            status.si_code != os.CLD_EXITED
            or status.si_status != 0
            or not result
            or len(result) % 2
        ):
            raise AudioError("Audio decoding failed or produced invalid PCM")
        return bytes(result)
    finally:
        # The group may still contain descendants even if FFmpeg has exited.
        try:
            # If another component reaped the leader, its PID may be reused.
            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            os.killpg(process.pid, signal.SIGKILL)
        except (ChildProcessError, ProcessLookupError):
            pass
        process.stdout.close()
        process.wait()
