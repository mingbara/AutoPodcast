"""Manage a dedicated loopback-only CLIProxyAPI instance for local development."""

import argparse
import json
import os
import secrets
import stat
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRIVATE = HERE.parent / ".cliproxyapi"
CONFIG = PRIVATE / "config.yaml"
COMPOSE = [
    "docker",
    "--context",
    "default",
    "compose",
    "--env-file",
    "/dev/null",
    "-p",
    "autopodcast-cliproxy",
    "-f",
    str(HERE / "cliproxy.compose.yml"),
]


def policy(key: str) -> dict[str, object]:
    return {
        "config-version": 8,
        "server": {
            "port": 8317,
            "kv-store": {"disabled": True},
            "response-compression": {"enabled": False},
        },
        "management": {"disable-control-panel": True, "allow-remote": False, "secret-key": ""},
        "access": {"api-keys": [key]},
        "oauth": {"auth-dir": "/auth"},
        "routing": {"retry": {"request-retry": 0, "max-retry-credentials": 1}},
        "observability": {
            "logs": {
                "debug": False,
                "logging-to-file": False,
                "request-log": False,
                "error-logs-max-files": 0,
            }
        },
    }


def setup() -> str:
    for directory in (PRIVATE, PRIVATE / "auth"):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise SystemExit("Expected an owner-only Gateway directory")
    if not os.path.lexists(CONFIG):
        config = policy(secrets.token_hex(32))
        with os.fdopen(os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
            json.dump(config, output, indent=2)
    info = CONFIG.lstat()
    if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFREG | 0o600:
        raise SystemExit("Expected a private regular Gateway configuration")
    raw = CONFIG.read_text()
    try:
        (key,) = json.loads(raw)["access"]["api-keys"]
    except (ValueError, KeyError, TypeError):
        raise SystemExit("Invalid Gateway configuration") from None
    if not isinstance(key, str) or len(key) != 64 or not key.isalnum():
        raise SystemExit("Invalid client credential")
    if raw != json.dumps(policy(key), indent=2):
        raise SystemExit("Gateway configuration differs from the generated policy")
    return key


def check(key: str) -> set[str]:
    port = subprocess.check_output([*COMPOSE, "port", "cliproxy", "8317"], text=True).strip()
    if port != "127.0.0.1:8317":
        raise SystemExit("Gateway loopback binding unavailable")
    aliases: set[str] = set()
    for credential, expected in [(None, 401), ("wrong", 401), (key, 200)]:
        conn = HTTPConnection("127.0.0.1", 8317, timeout=5)
        try:
            headers = {"Authorization": f"Bearer {credential}"} if credential else {}
            conn.request("GET", "/v1/models", headers=headers)
            response = conn.getresponse()
            if response.status != expected:
                raise SystemExit(f"Expected HTTP {expected}, got {response.status}")
            if expected == 200:
                models = json.loads(response.read(1048576))["data"]
                if not isinstance(models, list):
                    raise SystemExit("Invalid model list")
                aliases = {model["id"] for model in models}
                print(f"Gateway authentication passed (401/401/200). Listed models: {len(models)}")
        finally:
            conn.close()
    return aliases


def check_account() -> None:
    directory = PRIVATE / "auth"
    entries = set(directory.iterdir())
    credentials = [p for p in entries if p.name.startswith("codex-") and p.suffix == ".json"]
    if len(credentials) != 1 or entries - {
        credentials[0],
        credentials[0].with_suffix(".json.lock"),
    }:
        raise SystemExit("Expected exactly one Codex account")
    for path in entries:
        info = path.lstat()
        if (
            info.st_uid != os.geteuid()
            or info.st_mode != stat.S_IFREG | 0o600
            or info.st_nlink != 1
            or (path.suffix == ".lock" and info.st_size != 0)
        ):
            raise SystemExit("Expected private Codex account files")
    try:
        auth = json.loads(credentials[0].read_bytes())
    except (OSError, ValueError):
        raise SystemExit("Cannot verify the Codex account") from None
    if not isinstance(auth, dict) or auth.get("type") != "codex" or auth.get("disabled"):
        raise SystemExit("Expected an active Codex account")


def verify(flow: str, key: str) -> None:
    check_account()
    model = os.environ.get("AI_MODEL")
    if not model or model not in check(key):
        raise SystemExit("Set AI_MODEL to a listed, approved model")
    if os.environ.get("ALLOW_CLOUD_EXPORT") != "true" or not os.environ.get("G6_UPSTREAM"):
        raise SystemExit("Confirm ALLOW_CLOUD_EXPORT and G6_UPSTREAM before live verification")
    env = os.environ.copy()
    env.update(
        AI_API_KEY=key,
        AI_BASE_URL="http://127.0.0.1:8317/v1",
        G6_SERVICE="CLIProxyAPI",
        G6_VERSION="v8.1.31",
    )
    test = "tests/integration/test_gateway_summary.py::test_gateway_compatibility_live"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-qs",
            "--tb=short",
            "--run-live",
            "--cloud-consent",
            "--force-enable-socket",
            f"{test}[{flow}]",
        ],
        env=env,
        cwd=HERE.parent,
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["up", "down", "check", "login", "verify-direct", "verify-map-reduce"]
    )
    action = parser.parse_args().action
    os.environ.update(PROXY_UID=str(os.getuid()), PROXY_GID=str(os.getgid()))
    if action == "down":
        subprocess.run([*COMPOSE, "down"], check=True)
        return
    key = setup()
    if action == "up":
        subprocess.run([*COMPOSE, "up", "-d", "--wait"], check=True)
    elif action.startswith("verify-"):
        verify(action.removeprefix("verify-"), key)
    elif action == "login":
        subprocess.run(
            [
                *COMPOSE,
                "run",
                "--rm",
                "--no-deps",
                "cliproxy",
                "./CLIProxyAPI",
                "-local-model",
                "-config",
                "/CLIProxyAPI/config.yaml",
                "-codex-device-login",
                "-no-browser",
            ],
            check=True,
        )
    else:
        check(key)


if __name__ == "__main__":
    main()
