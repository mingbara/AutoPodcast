"""Bounded subprocess primitive; isolation must be provided by the caller.

Descendants can escape its process group. Complete lifecycle and aggregate
resource limits require an OS supervisor.
"""

import math
import os
import signal
import subprocess
import tempfile
from contextlib import nullcontext
from enum import StrEnum
from pathlib import Path


class ProcessFailure(StrEnum):
    INVALID_LIMITS = "Invalid process limits"
    IO = "Process launch or I/O failed"
    TIMEOUT = "Process exceeded its time limit"
    OUTPUT_LIMIT = "Process exceeded its output limit"
    NONZERO_EXIT = "Process exited unsuccessfully"


class ProcessError(ValueError):
    """Process failure without including the process's potentially private output."""

    def __init__(self, kind: ProcessFailure) -> None:
        super().__init__(kind.value)
        self.kind = kind


def run_bounded(
    command: list[str],
    *,
    env: dict[str, str],
    prlimit: Path,
    timeout: float,
    max_output: int,
    file_size_limit: int | None = None,
    stdin_path: Path | None = None,
    cwd: Path | None = None,
    separate_stderr: bool = False,
) -> bytes:
    """Limit accepted capture separately from the process's per-file write limit."""
    file_limit = max_output + 1 if file_size_limit is None else file_size_limit
    if (
        not command
        or not math.isfinite(timeout)
        or timeout <= 0
        or not 0 < max_output <= 1024 * 1024
        or not max_output < file_limit <= 16 * 1024 * 1024
    ):
        raise ProcessError(ProcessFailure.INVALID_LIMITS)
    try:
        with (
            tempfile.TemporaryFile() as output,
            tempfile.TemporaryFile() if separate_stderr else nullcontext(output) as diagnostics,
            stdin_path.open("rb") if stdin_path is not None else open(os.devnull, "rb") as source,
        ):
            process = subprocess.Popen(
                [str(prlimit), f"--fsize={file_limit}:{file_limit}", "--", *command],
                stdin=source,
                stdout=output,
                stderr=diagnostics,
                env=env,
                cwd=cwd,
                start_new_session=True,
            )
            try:
                process.wait(timeout=timeout)
            finally:
                # Descendants retaining stdout may survive the direct child. Kill the group
                # even when the child exits successfully; reap the direct child on all paths.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            diagnostic_size = os.fstat(diagnostics.fileno()).st_size if separate_stderr else 0
            if os.fstat(output.fileno()).st_size + diagnostic_size > max_output:
                raise ProcessError(ProcessFailure.OUTPUT_LIMIT)
            if process.returncode != 0:
                raise ProcessError(ProcessFailure.NONZERO_EXIT)
            output.seek(0)
            remaining = max_output - diagnostic_size
            result = output.read(remaining + 1)
            if len(result) > remaining:
                raise ProcessError(ProcessFailure.OUTPUT_LIMIT)
            return result
    except subprocess.TimeoutExpired:
        raise ProcessError(ProcessFailure.TIMEOUT) from None
    except OSError:
        raise ProcessError(ProcessFailure.IO) from None
