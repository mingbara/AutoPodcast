"""Exercise the Makefile targets with an offline uv stub."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MAKE = ["make", "--silent", "--no-print-directory", "-C", str(ROOT)]
FORMAT = "<run><--locked><--offline><ruff><format><--check><.>"
LINT = "<run><--locked><--offline><ruff><check><.>"
MYPY = "<run><--locked><--offline><mypy>"
PYRIGHT = "<run><--locked><--offline><pyright>"
STATIC = [FORMAT, LINT, MYPY, PYRIGHT]
TEST = (
    "<run><--locked><--offline><pytest><-m>"
    "<not live and not benchmark and not services and not dataset>"
)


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
        ([], [*STATIC, TEST]),
        (["--jobs=4", "check"], [*STATIC, TEST]),
        (["static"], STATIC),
        (["test"], [TEST]),
    ],
)
def test_make_targets(
    tmp_path: Path, check_env: dict[str, str], args: list[str], expected: list[str]
) -> None:
    result = subprocess.run(
        [*MAKE, *args], cwd=tmp_path, env=check_env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected


@pytest.mark.parametrize(
    ("tool", "expected"),
    [("mypy", [FORMAT, LINT, MYPY]), ("pyright", STATIC), ("pytest", [*STATIC, TEST])],
)
def test_make_check_propagates_failures(
    tmp_path: Path, check_env: dict[str, str], tool: str, expected: list[str]
) -> None:
    result = subprocess.run(
        [*MAKE, "--jobs=4", "--keep-going", "check"],
        cwd=tmp_path,
        env={**check_env, "AUTOPODCAST_TEST_FAIL": tool},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert result.stdout.splitlines() == expected
