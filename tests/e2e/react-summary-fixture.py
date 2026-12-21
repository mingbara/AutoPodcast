"""Local browser gate using real routes, synthetic transcripts and an injected runner."""

import sys
from pathlib import Path
from time import monotonic, sleep

from autopodcast.codex.codex_provider import Settings
from autopodcast.codex.codex_usage import Execution
from autopodcast.episodes.episode import rename_episode
from autopodcast.preview_server import serve_preview

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_preview_summary import Fake, synthetic  # noqa: E402


def main(root: Path) -> None:
    root.mkdir(mode=0o700)
    inbox = root / "imports"
    inbox.mkdir(mode=0o700)
    single = synthetic(inbox)
    multiple = synthetic(inbox, multi=True)
    rename_episode(single, title="單集測試")
    rename_episode(multiple, title="分段測試")
    direct = Fake(single, usage_events=True)
    mapped = Fake(multiple, usage_events=True)

    class SyntheticRunner:
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes | Execution:
            if b"not an intermediate map" in request:
                deadline = monotonic() + 30
                while not (root / "release").exists():
                    if monotonic() > deadline:
                        raise TimeoutError("Synthetic response was not released")
                    sleep(0.02)
                return direct.execute(request, schema, settings)
            return mapped.execute(request, schema, settings)

    serve_preview(
        [],
        0,
        lambda url: print(f"Open {url}", flush=True),
        import_dir=inbox,
        react_ui=True,
        summary_runner=SyntheticRunner(),
        summary_usage_events=True,
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
