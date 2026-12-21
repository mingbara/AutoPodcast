"""Create a new private synthetic inbox for the React browser gate."""

import hashlib
import sys
from pathlib import Path

from autopodcast.episodes.episode import create_workspace, rename_episode

# Reuse the offline integration fixtures without making tests a runtime dependency.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_local_preview import demo_workspace  # noqa: E402
from test_preview_summary import synthetic  # noqa: E402


def main(root: Path) -> None:
    root.mkdir(mode=0o700)
    demo = root / "demo"
    demo.mkdir()
    inbox = root / "imports"
    inbox.mkdir(mode=0o700)
    wav = root / "wav"
    wav.mkdir()
    demo_workspace(wav, "測試原音 WAV")
    workspace = demo_workspace(demo, "<script>夜間測試</script>", mp3=True)
    source = demo / "source.mp3"
    workspace.rename(inbox / ("import-" + hashlib.sha256(source.read_bytes()).hexdigest()))
    source = demo / "source.wav"
    create_workspace(
        source,
        inbox / ("import-" + hashlib.sha256(source.read_bytes()).hexdigest()),
        "x-asr",
        "zh-TW",
        title="尚未轉錄的單集",
    )
    transcribed = synthetic(inbox)
    rename_episode(transcribed, title="等待摘要")
    (next((transcribed / "summary-tasks").iterdir()) / "codex-direct-response.json").write_bytes(
        b"{}"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
