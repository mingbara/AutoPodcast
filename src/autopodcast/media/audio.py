"""Bounded local decoding to the PCM format used by speech recognition."""

import json
import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path


class AudioError(ValueError):
    """Audio could not be safely decoded under the requested limits."""


@dataclass(frozen=True)
class AudioDecodeInfo:
    """Metadata-based duration comparison; not proof of media completeness."""

    duration_checked: bool
    decoded_bytes: int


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
    result = _decode_source(source, max_input_bytes, max_output_bytes, timeout_seconds)
    assert isinstance(result, bytes)
    return result


def decode_pcm_chunks(
    source: Path,
    on_chunk: Callable[[bytes], None],
    *,
    chunk_bytes: int = 20 * 32_000,
    max_input_bytes: int = 1024 * 1024 * 1024,
    max_output_bytes: int = 12 * 60 * 60 * 32_000,
    timeout_seconds: float = 86_400,
) -> AudioDecodeInfo:
    """Decode into bounded 16 kHz PCM windows, calling ``on_chunk`` synchronously.

    The callback may run before FFmpeg has successfully exited; callers must not
    publish results until this function returns. Full windows are followed by at
    most one shorter, sample-aligned final window. The deadline includes time
    spent in the callback but cannot interrupt it. Process isolation, trusted
    directories and external supervision have the same requirements as
    ``decode_pcm``. No temporary PCM file is written by this function.
    """
    if (
        not callable(on_chunk)
        or type(chunk_bytes) is not int
        or not 0 < chunk_bytes <= 64 * 1024 * 1024
        or chunk_bytes % 32
    ):
        raise ValueError("Chunk size must be a positive whole millisecond within 64 MiB")
    result = _decode_source(
        source, max_input_bytes, max_output_bytes, timeout_seconds, on_chunk, chunk_bytes
    )
    assert isinstance(result, AudioDecodeInfo)
    return result


def _decode_source(
    source: Path,
    max_input_bytes: int,
    max_output_bytes: int,
    timeout_seconds: float,
    on_chunk: Callable[[bytes], None] | None = None,
    chunk_bytes: int = 0,
) -> bytes | AudioDecodeInfo:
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

    callback_failure: OSError | None = None

    def invoke_callback(pcm: bytes) -> None:
        nonlocal callback_failure
        assert on_chunk is not None
        try:
            on_chunk(pcm)
        except OSError as exc:
            callback_failure = exc
            raise

    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        active_error: BaseException | None = None
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= max_input_bytes:
                raise AudioError("Audio must be a non-empty regular file within the input limit")
            if on_chunk is None:
                result = _decode(fd, max_output_bytes, timeout_seconds)
                assert isinstance(result, bytes)
                return result
            deadline = time.monotonic() + timeout_seconds
            expected = _probe_duration(fd, min(30.0, timeout_seconds))
            os.lseek(fd, 0, os.SEEK_SET)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AudioError("Audio decoding timed out")
            return _decode(fd, max_output_bytes, remaining, invoke_callback, chunk_bytes, expected)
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
        if exc is callback_failure:
            raise
        error = AudioError("Local audio I/O failed")
        for note in getattr(exc, "__notes__", ()):
            if note in _SAFE_CLEANUP_NOTES:
                error.add_note(note)
        raise error from None


def _probe_duration(audio: int, timeout: float) -> Decimal | None:
    """Read the first audio stream's declared duration with bounded output/time."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "fd",
        "-fd",
        str(audio),
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=duration",
        "-of",
        "json",
        "-i",
        "fd:",
    ]
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=(audio,),
            start_new_session=True,
        )
    except OSError:
        raise AudioError("Cannot start ffprobe") from None
    assert process.stdout is not None
    output = bytearray()
    active_error: BaseException | None = None
    try:
        selector = selectors.DefaultSelector()
        selector_error: BaseException | None = None
        try:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise AudioError("Audio metadata inspection timed out")
                chunk = os.read(process.stdout.fileno(), min(4096, 16385 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > 16384:
                    raise AudioError("Audio metadata inspection output exceeds limit")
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
        while True:
            try:
                status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                raise AudioError("Audio metadata child status is unavailable") from None
            if status is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AudioError("Audio metadata inspection timed out")
            time.sleep(min(0.01, remaining))
        if status.si_code != os.CLD_EXITED or status.si_status != 0:
            raise AudioError("Audio metadata inspection failed")
        try:
            metadata = json.loads(output)
            streams = metadata["streams"]
            if (
                not isinstance(streams, list)
                or len(streams) != 1
                or not isinstance(streams[0], dict)
            ):
                raise ValueError
            duration = streams[0].get("duration")
            if duration is None or duration == "N/A":
                return None
            if not isinstance(duration, str) or len(duration) > 64:
                raise ValueError
            parsed = Decimal(duration)
            if not parsed.is_finite() or parsed <= 0 or parsed > 86_400:
                raise ValueError
            return parsed
        except (ValueError, KeyError, TypeError, InvalidOperation):
            raise AudioError("Audio metadata inspection returned invalid data") from None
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


def _decode(
    audio: int,
    limit: int,
    timeout: float,
    on_chunk: Callable[[bytes], None] | None = None,
    chunk_bytes: int = 0,
    expected_seconds: Decimal | None = None,
) -> bytes | AudioDecodeInfo:
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-copyts",
        "-protocol_whitelist",
        "fd",
        "-fd",
        str(audio),
        "-i",
        "fd:",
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
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            pass_fds=(audio,),
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        raise AudioError("Cannot start FFmpeg") from None
    assert process.stdout is not None
    result = bytearray()
    total_bytes = 0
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
                chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - total_bytes))
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > limit:
                    raise AudioError("Decoded audio exceeds the output limit")
                result.extend(chunk)
                if on_chunk is not None:
                    while len(result) >= chunk_bytes:
                        window = bytes(result[:chunk_bytes])
                        del result[:chunk_bytes]
                        on_chunk(window)
                        if time.monotonic() >= deadline:
                            raise AudioError("Audio decoding timed out")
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
            or not total_bytes
            or total_bytes % 2
        ):
            raise AudioError("Audio decoding failed or produced invalid PCM")
        if on_chunk is not None:
            if expected_seconds is not None:
                actual_seconds = Decimal(total_bytes) / Decimal(32_000)
                tolerance = min(
                    max(Decimal("0.05"), min(Decimal("2"), expected_seconds / 200)),
                    expected_seconds / 10,
                )
                if actual_seconds + tolerance < expected_seconds:
                    raise AudioError(
                        "Decoded audio is substantially shorter than its reported duration"
                    )
            if result:
                on_chunk(bytes(result))
                if time.monotonic() >= deadline:
                    raise AudioError("Audio decoding timed out")
            return AudioDecodeInfo(expected_seconds is not None, total_bytes)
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
