"""Serve a fresh synthetic inbox and hold the first fake ASR window until released."""

import sys
import wave
from pathlib import Path
from time import monotonic, sleep

from autopodcast.preview_server import serve_preview
from autopodcast.speech.asr import ASRSegment


class FakeASR:
    model_id = "synthetic-react-jobs"
    checkpoint_key = "synthetic-react-jobs-v1"

    def __init__(self, release: Path) -> None:
        self.release = release
        self.calls = 0

    def transcribe(self, pcm: bytes) -> list[ASRSegment]:
        self.calls += 1
        deadline = monotonic() + 20
        while self.calls == 1 and not self.release.exists():
            if monotonic() >= deadline:
                raise TimeoutError("Synthetic test did not release the first window")
            sleep(0.02)
        return [ASRSegment(0, len(pcm) // 32, "<script>synthetic transcript</script>")]


def main(root: Path) -> None:
    root.mkdir(mode=0o700)
    inbox = root / "imports"
    inbox.mkdir(mode=0o700)
    with wave.open(str(root / "synthetic.wav"), "wb") as writer:
        writer.setparams((1, 1, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x81" * 16_000 * 21)
    fake = FakeASR(root / "release")
    serve_preview(
        [],
        0,
        lambda url: print(f"Open {url}", flush=True),
        import_dir=inbox,
        react_ui=True,
        backend=lambda _: fake,
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
