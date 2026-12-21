"""Prepare private synthetic recovery fixtures; never invoke a real provider."""

import json
import sys
from pathlib import Path

from autopodcast.codex.codex_provider import CodexError, Settings, run_direct, run_map
from autopodcast.episodes.episode import episode_summary_target, rename_episode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_preview_summary import Fake, synthetic  # noqa: E402


def main(root: Path) -> None:
    root.mkdir(mode=0o700)
    inbox = root / "imports"
    inbox.mkdir(mode=0o700)
    direct = synthetic(inbox)
    unknown = synthetic(inbox, multi=True)
    rename_episode(direct, title="引文修正測試")
    rename_episode(unknown, title="結果不明測試")
    settings = Settings("gpt-6-luna", "medium")

    class Rejected(Fake):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            raw = super().execute(request, schema, settings)
            assert isinstance(raw, bytes)
            reply = json.loads(raw)
            reply["quotes"] = [
                {"quote": "fabricated synthetic quote", "segment_ids": ["segment-1"]}
            ]
            return json.dumps(reply).encode()

    class Unknown:
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            raise CodexError("Synthetic failure; delivery unknown")

    with episode_summary_target(direct) as (task, source, directory):
        try:
            run_direct(
                task,
                source,
                directory,
                settings,
                Rejected(direct),
                confirm=lambda _: True,
                included_only=True,
            )
        except CodexError as exc:
            assert "Quote not found" in str(exc)
        else:
            raise AssertionError("Synthetic quote must fail")
    original = next(direct.glob("summary-tasks/*/codex-direct-response.json"))
    (root / "original.json").write_bytes(original.read_bytes())
    with episode_summary_target(unknown) as (task, source, directory):
        try:
            run_map(
                task,
                "c001",
                source,
                directory,
                settings,
                Unknown(),
                confirm=lambda _: True,
                included_only=True,
            )
        except CodexError:
            pass
        else:
            raise AssertionError("Synthetic failure was not retained")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
