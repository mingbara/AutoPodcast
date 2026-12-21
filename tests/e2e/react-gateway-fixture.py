"""Synthetic Gateway browser fixture with one rejected and one multi-chunk episode."""

import sys
from pathlib import Path
from time import monotonic, sleep

from autopodcast.codex.codex_provider import Settings
from autopodcast.codex.codex_usage import Execution
from autopodcast.episodes.episode import rename_episode
from autopodcast.preview_server import serve_preview

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_preview_summary import Fake, simulated_gateway, synthetic  # noqa: E402


def main(root: Path) -> None:
    root.mkdir(mode=0o700)
    inbox = root / "imports"
    inbox.mkdir(mode=0o700)
    direct = synthetic(inbox)
    multi = synthetic(inbox, multi=True)
    rename_episode(direct, title="單集修正")
    rename_episode(multi, title="分段測試")

    class Pausable(Fake):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes | Execution:
            if "--episode" in sys.argv[2:] and not self.calls:
                (root / "started").touch()
                deadline = monotonic() + 40
                while not (root / "release").exists():
                    if monotonic() >= deadline:
                        raise TimeoutError
                    sleep(0.03)
            return super().execute(request, schema, settings)

    serve_preview(
        [],
        0,
        lambda url: print(f"Open {url}", flush=True),
        import_dir=inbox,
        react_ui=True,
        summary_runner=Fake(direct),
        gateway=simulated_gateway(
            Fake(direct),
            Pausable(multi),
            reject_direct=True,
            cloud_labels="--cloud-labels" in sys.argv[2:],
        ),
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
