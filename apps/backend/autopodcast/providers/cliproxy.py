"""Validate the local CLIProxyAPI deployment without starting Docker or contacting a model."""

import json
import os
import stat
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from autopodcast.providers.base import ProviderError

URL = "http://127.0.0.1:8317/v1"
MODEL = "gpt-6-luna"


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


def client_key(private: Path) -> str:
    for directory in (private, private / "auth"):
        check_directory(directory)
    config = private / "config.yaml"
    info = config.lstat()
    if info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_mode != stat.S_IFREG | 0o600:
        raise ProviderError("Expected a private regular Gateway configuration")
    raw = config.read_text()
    try:
        (key,) = json.loads(raw)["access"]["api-keys"]
    except (ValueError, KeyError, TypeError):
        raise ProviderError("Invalid Gateway configuration") from None
    if not isinstance(key, str) or len(key) != 64 or not key.isalnum():
        raise ProviderError("Invalid client credential")
    if raw != json.dumps(policy(key), indent=2):
        raise ProviderError("Gateway configuration differs from the generated policy")
    return key


def check_directory(directory: Path) -> None:
    info = directory.lstat()
    if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
        raise ProviderError("Expected an owner-only Gateway directory")


def check_account(private: Path) -> tuple[str, bytes]:
    directory = private / "auth"
    entries = set(directory.iterdir())
    credentials = [p for p in entries if p.name.startswith("codex-") and p.suffix == ".json"]
    if len(credentials) != 1 or entries - {
        credentials[0],
        credentials[0].with_suffix(".json.lock"),
    }:
        raise ProviderError("Expected exactly one Codex account")
    for path in entries:
        info = path.lstat()
        if (
            info.st_uid != os.geteuid()
            or info.st_mode != stat.S_IFREG | 0o600
            or info.st_nlink != 1
            or (path.suffix == ".lock" and info.st_size != 0)
        ):
            raise ProviderError("Expected private Codex account files")
    try:
        raw = credentials[0].read_bytes()
        auth = json.loads(raw)
    except (OSError, ValueError):
        raise ProviderError("Cannot verify the Codex account") from None
    if not isinstance(auth, dict) or auth.get("type") != "codex" or auth.get("disabled"):
        raise ProviderError("Expected an active Codex account")

    return credentials[0].name, sha256(raw).digest()


@dataclass(frozen=True, repr=False)
class LocalRoute:
    directory: Path
    key: str = field(repr=False)
    account: tuple[str, bytes] = field(repr=False)

    @classmethod
    def load(cls, directory: Path) -> "LocalRoute":
        if not directory.is_absolute():
            raise ProviderError("AI_CLIPROXY_DIR must be absolute")
        try:
            return cls(directory, client_key(directory), check_account(directory))
        except (OSError, ValueError, RecursionError):
            raise ProviderError(
                "Check private CLIProxyAPI configuration and single Codex login"
            ) from None
