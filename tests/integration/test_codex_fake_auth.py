"""Optional, offline compatibility check using a synthetic invalid API key only."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from autopodcast.codex.codex_process import run_bounded
from autopodcast.codex.codex_provider import _sandbox_base


@pytest.mark.skipif(
    os.environ.get("AUTOPODCAST_TEST_CACHED_CODEX") != "1",
    reason="requires explicitly enabled cached Codex CLI and Linux user namespaces",
)
def test_cached_cli_rejects_fake_api_login_in_offline_sandbox(tmp_path: Path) -> None:
    codex, nix, prlimit, bwrap = (
        shutil.which("codex"),
        shutil.which("nix-store"),
        shutil.which("prlimit"),
        shutil.which("bwrap")
        or next(iter(sorted(Path("/nix/store").glob("*bubblewrap*/bin/bwrap"))), None),
    )
    assert codex and nix and prlimit and bwrap
    executable = Path(codex).resolve()
    cert = Path("/etc/ssl/certs/ca-certificates.crt").resolve()
    closure = (
        run_bounded(
            [nix, "-qR", str(executable), str(cert)],
            env={"PATH": os.environ.get("PATH", "")},
            prlimit=Path(prlimit),
            timeout=30,
            max_output=128 * 1024,
        )
        .decode()
        .splitlines()
    )
    home = tmp_path / "synthetic-codex-home"
    home.mkdir()
    (home / "auth.json").write_text('{"OPENAI_API_KEY":"sk-synthetic-not-real"}')
    base = _sandbox_base(Path(bwrap), closure, executable, cert, home, network=False)
    result = subprocess.run(
        [
            *base,
            "--",
            str(executable),
            "-a",
            "never",
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-c",
            'model_provider="openai"',
            "-c",
            'forced_login_method="chatgpt"',
            "synthetic only",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={},
        timeout=15,
        check=False,
    )
    output = result.stdout.decode("utf-8", errors="replace").lower()
    assert result.returncode != 0
    assert any(word in output for word in ("login", "log in", "authentication", "api key"))
