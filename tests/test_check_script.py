"""Exercise the local and CI check entry point with an offline uv stub."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check"
FORMAT = "<run><--locked><--offline><ruff><format><--check><.>"
LINT = "<run><--locked><--offline><ruff><check><.>"
TYPE_CHECK = "<run><--locked><--offline><mypy>"
TEST = "<run><--locked><--offline><pytest><-m><not live and not benchmark and not services>"


@pytest.fixture
def check_env(tmp_path: Path) -> dict[str, str]:
    stub = tmp_path / "uv"
    stub.write_text(
        "#!/bin/sh\n"
        'test "$PWD" = "$AUTOPODCAST_TEST_ROOT" || exit 19\n'
        "printf '<%s>' \"$@\"\n"
        "printf '\\n'\n"
        'if [ "$4" = "${AUTOPODCAST_TEST_FAIL:-}" ]; then exit 17; fi\n',
        encoding="utf-8",
    )
    stub.chmod(0o700)
    return {
        "PATH": os.pathsep.join([str(tmp_path), os.environ["PATH"]]),
        "AUTOPODCAST_TEST_ROOT": str(ROOT),
    }


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], [FORMAT, LINT, TYPE_CHECK, TEST]),
        (["all"], [FORMAT, LINT, TYPE_CHECK, TEST]),
        (["static"], [FORMAT, LINT, TYPE_CHECK]),
        (["test"], [TEST]),
    ],
)
def test_check_modes(
    tmp_path: Path, check_env: dict[str, str], args: list[str], expected: list[str]
) -> None:
    result = subprocess.run(
        [SCRIPT, *args], cwd=tmp_path, env=check_env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected


@pytest.mark.parametrize("args", [["unknown"], ["static", "test"]])
def test_rejects_invalid_arguments(
    tmp_path: Path, check_env: dict[str, str], args: list[str]
) -> None:
    result = subprocess.run(
        [SCRIPT, *args], cwd=tmp_path, env=check_env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert "Usage:" in result.stderr


def test_stops_on_first_failure(tmp_path: Path, check_env: dict[str, str]) -> None:
    result = subprocess.run(
        [SCRIPT],
        cwd=tmp_path,
        env={**check_env, "AUTOPODCAST_TEST_FAIL": "mypy"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 17
    assert result.stdout.splitlines() == [FORMAT, LINT, TYPE_CHECK]
