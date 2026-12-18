"""Manage a dedicated loopback-only CLIProxyAPI instance for local development."""

import argparse
import json
import os
import secrets
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path

from autopodcast.providers.base import ProviderError
from autopodcast.providers.cliproxy import check_account, check_directory, client_key, policy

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


def setup() -> str:
    for directory in (PRIVATE, PRIVATE / "auth"):
        directory.mkdir(mode=0o700, exist_ok=True)
        check_directory(directory)
    if not os.path.lexists(CONFIG):
        config = policy(secrets.token_hex(32))
        with os.fdopen(os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
            json.dump(config, output, indent=2)
    return client_key(PRIVATE)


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


def verify(flow: str, key: str) -> None:
    check_account(PRIVATE)
    model = os.environ.get("AI_MODEL")
    if not model or model not in check(key):
        raise SystemExit("Set AI_MODEL to a listed, approved model")
    if os.environ.get("ALLOW_CLOUD_EXPORT") != "true" or not os.environ.get("G6_UPSTREAM"):
        raise SystemExit("Confirm ALLOW_CLOUD_EXPORT and G6_UPSTREAM before live verification")
    env = os.environ.copy()
    env.pop("AI_CLIPROXY_DIR", None)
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
    try:
        main()
    except ProviderError as exc:
        raise SystemExit(str(exc)) from None
