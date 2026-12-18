"""Exercise the local Compose wrapper without Docker, credentials or sockets."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _invoke(tmp_path: Path, action: str) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "infrastructure" / "cliproxy.py"
    if not script.exists():
        script.parent.mkdir()
        shutil.copyfile(Path(__file__).parents[2] / "infrastructure" / script.name, script)
        docker = tmp_path / "docker"
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        docker.chmod(0o700)
    return subprocess.run(
        [sys.executable, "-I", str(script), action],
        env={"PATH": str(tmp_path)},
        capture_output=True,
        text=True,
    )


def test_cliproxy_separate_private_state(tmp_path: Path) -> None:
    started = _invoke(tmp_path, "up")
    private = tmp_path / ".cliproxyapi"
    config = private / "config.yaml"
    assert started.returncode == 0 and "cliproxy.compose.yml" in started.stdout
    assert "autopodcast-cliproxy" in started.stdout
    assert private.stat().st_mode & 0o777 == 0o700
    assert config.stat().st_mode & 0o777 == 0o600
    data = json.loads(config.read_text())
    assert data["routing"]["retry"] == {"request-retry": 0, "max-retry-credentials": 1}
    assert data["management"]["disable-control-panel"]
    assert data["oauth"]["auth-dir"] == "/auth"
    (key,) = data["access"]["api-keys"]
    login = _invoke(tmp_path, "login")
    assert login.returncode == 0 and "-codex-device-login" in login.stdout
    assert key not in started.stdout + started.stderr + login.stdout + login.stderr
    assert _invoke(tmp_path, "down").returncode == 0
    assert json.loads(config.read_text()) == data
    config.chmod(0o644)
    assert _invoke(tmp_path, "up").returncode != 0


@pytest.mark.parametrize("name", ["", ".cliproxyapi/auth", ".cliproxyapi/config.yaml"])
def test_cliproxy_refuses_symlinks(tmp_path: Path, name: str) -> None:
    private = tmp_path / ".cliproxyapi"
    elsewhere = tmp_path / "other"
    elsewhere.mkdir(mode=0o700)
    if name:
        private.mkdir(mode=0o700)
    (tmp_path / (name or ".cliproxyapi")).symlink_to(elsewhere)
    result = _invoke(tmp_path, "up")
    assert result.returncode != 0 and not result.stdout
    assert not list(elsewhere.iterdir())


@pytest.mark.parametrize("action", ["up", "login", "verify-direct"])
def test_cliproxy_rejects_changed_policy(tmp_path: Path, action: str) -> None:
    assert _invoke(tmp_path, "up").returncode == 0
    config = tmp_path / ".cliproxyapi" / "config.yaml"
    data = json.loads(config.read_text())
    data["routing"]["retry"]["request-retry"] = 3
    config.write_text(json.dumps(data, indent=2))
    result = _invoke(tmp_path, action)
    assert result.returncode != 0 and "policy" in result.stderr and not result.stdout


@pytest.mark.parametrize(
    "case",
    ["missing", "multiple", "symlink", "public", "wrong", "disabled", "nonempty-lock", "valid"],
)
def test_cliproxy_single_account(tmp_path: Path, case: str) -> None:
    assert _invoke(tmp_path, "up").returncode == 0
    auth = tmp_path / ".cliproxyapi" / "auth"
    file = auth / "codex-fixture.json"
    if case != "missing":
        file.write_text(
            json.dumps(
                {"type": "other" if case == "wrong" else "codex", "disabled": case == "disabled"}
            )
        )
        file.chmod(0o644 if case == "public" else 0o600)
        if case == "multiple":
            shutil.copy(file, auth / "codex-second.json")
        if case == "symlink":
            file.rename(tmp_path / "other")
            file.symlink_to(tmp_path / "other")
        if case in ("nonempty-lock", "valid"):
            file.with_suffix(".json.lock").touch(mode=0o600)
            if case == "nonempty-lock":
                file.with_suffix(".json.lock").write_bytes(b"unexpected")
    result = _invoke(tmp_path, "verify-direct")
    assert result.returncode != 0
    assert ("Set AI_MODEL" in result.stderr) == (case == "valid")
    assert not result.stdout
