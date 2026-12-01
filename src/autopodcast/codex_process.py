"""Bounded subprocess primitive for future Codex preflights.

This does not isolate the filesystem or network and must not launch Codex on
its own. Descendants can escape its process group. Complete lifecycle and
resource limits require an OS supervisor.
"""

import math
import os
import signal
import subprocess
import tempfile
from pathlib import Path


class ProcessError(ValueError):
    """Process failure without including the process's potentially private output."""


def run_bounded(
    command: list[str], *, env: dict[str, str], prlimit: Path, timeout: float, max_output: int
) -> bytes:
    """Run a trusted executable, limit each output file, and clean up its process group."""
    if (
        not command
        or not math.isfinite(timeout)
        or timeout <= 0
        or not 0 < max_output <= 1024 * 1024
    ):
        raise ProcessError("Invalid process limits")
    process: subprocess.Popen[bytes] | None = None
    try:
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen(
                [str(prlimit), f"--fsize={max_output + 1}:{max_output + 1}", "--", *command],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                env=env,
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
            if process.returncode != 0 or os.fstat(output.fileno()).st_size > max_output:
                raise ProcessError("Process failed or exceeded its output limit")
            output.seek(0)
            result = output.read(max_output + 1)
            if len(result) > max_output:
                raise ProcessError("Process failed or exceeded its output limit")
            return result
    except (OSError, subprocess.TimeoutExpired):
        raise ProcessError("Process could not complete within its limits") from None
