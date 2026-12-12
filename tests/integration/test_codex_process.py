"""The process helper runs harmless local children, never Codex or a network client."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autopodcast.codex.codex_process import ProcessError, ProcessFailure, run_bounded


@pytest.fixture
def prlimit() -> Path:
    path = shutil.which("prlimit")
    if path is None:
        pytest.skip("Linux prlimit is not available")
    return Path(path)


def run(code: str, prlimit: Path, *, timeout: float = 5, max_output: int = 1024) -> bytes:
    return run_bounded(
        [sys.executable, "-c", code],
        env={"PATH": os.environ.get("PATH", "")},
        prlimit=prlimit,
        timeout=timeout,
        max_output=max_output,
    )


def test_returns_bounded_output(prlimit: Path) -> None:
    assert run("print('local synthetic')", prlimit) == b"local synthetic\n"


def test_separate_stderr_preserves_stdout_and_combined_cap(prlimit: Path) -> None:
    def invoke(limit: int) -> bytes:
        return run_bounded(
            [sys.executable, "-c", "import os; os.write(1, b'json'); os.write(2, b'private')"],
            env={},
            prlimit=prlimit,
            timeout=5,
            max_output=limit,
            separate_stderr=True,
        )

    assert invoke(11) == b"json"
    with pytest.raises(ProcessError, match="output limit") as exc:
        invoke(10)
    assert "private" not in str(exc.value)


def test_explicit_stdin_and_workdir(prlimit: Path, tmp_path: Path) -> None:
    source = tmp_path / "synthetic-input"
    source.write_bytes(b"synthetic only")
    result = run_bounded(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
        env={},
        prlimit=prlimit,
        timeout=5,
        max_output=100,
        stdin_path=source,
        cwd=tmp_path,
    )
    assert result == b"synthetic only"


def test_output_limit_and_errors_do_not_leak_output(prlimit: Path) -> None:
    with pytest.raises(ProcessError) as exc:
        run("import os; os.write(2, b'private sentinel' * 1000)", prlimit, max_output=100)
    assert exc.value.kind is ProcessFailure.OUTPUT_LIMIT
    assert "private sentinel" not in str(exc.value)


def test_file_write_cap_can_exceed_accepted_capture(prlimit: Path, tmp_path: Path) -> None:
    result = run_bounded(
        [sys.executable, "-c", "open('private-state', 'wb').write(b'x' * 700_000)"],
        env={},
        prlimit=prlimit,
        timeout=5,
        max_output=512 * 1024,
        file_size_limit=1024 * 1024,
        cwd=tmp_path,
    )
    assert result == b""
    assert (tmp_path / "private-state").stat().st_size == 700_000


def test_wider_write_cap_does_not_allow_a_larger_capture(prlimit: Path) -> None:
    with pytest.raises(ProcessError) as exc:
        run_bounded(
            [sys.executable, "-c", "import os; os.write(1, b'x' * 200); os.lseek(1, 0, 0)"],
            env={},
            prlimit=prlimit,
            timeout=5,
            max_output=100,
            file_size_limit=1024,
        )
    assert exc.value.kind is ProcessFailure.OUTPUT_LIMIT


def test_child_cannot_hide_oversized_output_by_seeking(prlimit: Path) -> None:
    with pytest.raises(ProcessError, match="limit"):
        run("import os; os.write(1, b'x' * 101); os.lseek(1, 0, 0)", prlimit, max_output=100)


def test_nonzero_does_not_leak_output(prlimit: Path) -> None:
    with pytest.raises(ProcessError) as exc:
        run("import sys; print('private sentinel'); sys.exit(7)", prlimit)
    assert exc.value.kind is ProcessFailure.NONZERO_EXIT
    assert "private sentinel" not in str(exc.value)


def test_launch_failure_does_not_leak_path(tmp_path: Path) -> None:
    with pytest.raises(ProcessError) as exc:
        run("pass", tmp_path / "private-launch-sentinel")
    assert exc.value.kind is ProcessFailure.IO
    assert "private-launch-sentinel" not in str(exc.value)


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -1.0, 0.0])
def test_invalid_timeout_rejected_before_spawn(
    timeout: float, prlimit: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not spawn")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    with pytest.raises(ProcessError, match="Invalid"):
        run("pass", prlimit, timeout=timeout)


def _sleeping_child(marker: Path) -> str:
    return (
        "import os,pathlib,time; "
        f"pathlib.Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )


def test_timeout_stops_child(prlimit: Path, tmp_path: Path) -> None:
    marker = tmp_path / "pid"
    code = _sleeping_child(marker)
    with pytest.raises(ProcessError) as exc:
        run(code, prlimit, timeout=1)
    assert exc.value.kind is ProcessFailure.TIMEOUT
    pid = int(marker.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_cancellation_reaps_child(
    prlimit: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "pid"

    class InterruptingPopen(subprocess.Popen[bytes]):
        first = True

        def wait(self, timeout: float | None = None) -> int:
            if self.first:
                self.first = False
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert marker.exists()
                raise KeyboardInterrupt
            return super().wait(timeout)

    monkeypatch.setattr(subprocess, "Popen", InterruptingPopen)
    code = _sleeping_child(marker)
    with pytest.raises(KeyboardInterrupt):
        run(code, prlimit)
    with pytest.raises(ProcessLookupError):
        os.kill(int(marker.read_text()), 0)


def test_success_cleans_up_descendants(prlimit: Path, tmp_path: Path) -> None:
    marker = tmp_path / "late-write"
    child = f"import time,pathlib; time.sleep(1); pathlib.Path({str(marker)!r}).write_text('bad')"
    parent = f"import subprocess,sys; subprocess.Popen([sys.executable, '-c', {child!r}])"
    assert run(parent, prlimit) == b""
    time.sleep(1.3)
    assert not marker.exists()
