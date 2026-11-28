"""Bounded local decoding to the PCM format used by speech recognition."""

import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path


class AudioError(ValueError):
    """Audio could not be safely decoded under the requested limits."""


_FILE_CLEANUP_NOTE = "Audio file cleanup failed"
_SELECTOR_CLEANUP_NOTE = "FFmpeg selector cleanup failed"
_DECODER_CLEANUP_NOTE = "FFmpeg cleanup failed; external supervision may be required"
_GROUP_CLEANUP_NOTE = "FFmpeg process-group cleanup failed"
_STDOUT_CLEANUP_NOTE = "FFmpeg stdout cleanup failed"
_CHILD_WAIT_NOTE = "FFmpeg child wait failed"
_CLEANUP_TIMEOUT_NOTE = "FFmpeg cleanup timed out; external supervision required"
_SAFE_CLEANUP_NOTES = (
    _FILE_CLEANUP_NOTE,
    _SELECTOR_CLEANUP_NOTE,
    _DECODER_CLEANUP_NOTE,
    _GROUP_CLEANUP_NOTE,
    _STDOUT_CLEANUP_NOTE,
    _CHILD_WAIT_NOTE,
    _CLEANUP_TIMEOUT_NOTE,
)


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
    Timestamp gaps are compensated using FFmpeg's audio resampler. Timing is
    subject to stream timestamps and resampling; completeness is not verified.
    The timeout starts after opening the file and excludes cleanup; use an
    external supervisor for a hard deadline on the entire operation.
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
        active_error: BaseException | None = None
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= max_input_bytes:
                raise AudioError("Audio must be a non-empty regular file within the input limit")
            return _decode(fd, max_output_bytes, timeout_seconds)
        except BaseException as exc:
            active_error = exc
            raise
        finally:
            try:
                os.close(fd)
            except OSError as exc:
                if active_error is None:
                    exc.add_note(_FILE_CLEANUP_NOTE)
                    raise
                active_error.add_note(_FILE_CLEANUP_NOTE)
    except OSError as exc:
        error = AudioError("Local audio I/O failed")
        for note in getattr(exc, "__notes__", ()):
            if note in _SAFE_CLEANUP_NOTES:
                error.add_note(note)
        raise error from None


def _decode(audio: int, limit: int, timeout: float) -> bytes:
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-copyts",
        "-protocol_whitelist",
        "pipe",
        "-i",
        "pipe:0",
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        "aresample=16000:async=1:first_pts=0:min_hard_comp=0.001",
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
    except OSError:
        raise AudioError("Cannot start FFmpeg") from None
    assert process.stdout is not None
    result = bytearray()
    active_error: BaseException | None = None
    try:
        selector = selectors.DefaultSelector()
        selector_error: BaseException | None = None
        try:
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
        except BaseException as exc:
            selector_error = exc
            raise
        finally:
            try:
                selector.close()
            except OSError as exc:
                if selector_error is None:
                    exc.add_note(_SELECTOR_CLEANUP_NOTE)
                    raise
                selector_error.add_note(_SELECTOR_CLEANUP_NOTE)
        # Observe the leader without reaping it: its PID must remain reserved
        # until after group cleanup, so killpg cannot target a recycled group ID.
        while True:
            try:
                status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                raise AudioError("FFmpeg child status is unavailable") from None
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
    except BaseException as exc:
        active_error = exc
        raise
    finally:
        try:
            _cleanup(process)
        except (OSError, AudioError) as exc:
            if active_error is None:
                raise
            active_error.add_note(_DECODER_CLEANUP_NOTE)
            for note in getattr(exc, "__notes__", ()):
                if note in _SAFE_CLEANUP_NOTES:
                    active_error.add_note(note)


def _cleanup(process: subprocess.Popen[bytes]) -> None:
    """Attempt group termination and bounded reaping without masking earlier failures."""
    assert process.stdout is not None
    failure: OSError | AudioError | None = None
    group_failed = False

    def record(error: OSError | AudioError, note: str) -> None:
        nonlocal failure
        if failure is None:
            failure = error
        failure.add_note(note)

    try:
        # If another component reaped the leader, its PID may be reused.
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        os.killpg(process.pid, signal.SIGKILL)
    except (ChildProcessError, ProcessLookupError):
        pass
    except OSError as exc:
        group_failed = True
        record(exc, _GROUP_CLEANUP_NOTE)

    try:
        process.stdout.close()
    except OSError as exc:
        record(exc, _STDOUT_CLEANUP_NOTE)

    try:
        process.wait(timeout=0 if group_failed else 1)
    except subprocess.TimeoutExpired:
        record(
            AudioError(_CLEANUP_TIMEOUT_NOTE),
            _CLEANUP_TIMEOUT_NOTE,
        )
    except OSError as exc:
        record(exc, _CHILD_WAIT_NOTE)

    if failure is not None:
        raise failure
