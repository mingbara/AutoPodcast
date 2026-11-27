"""Exercise the pinned audio tools using a generated, non-sensitive fixture."""

import json
import subprocess
from pathlib import Path


def test_ffmpeg_and_ffprobe(tmp_path: Path) -> None:
    audio = tmp_path / "silence.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "0.1",
            "-c:a",
            "pcm_s16le",
            str(audio),
        ],
        check=True,
        timeout=10,
    )
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-of",
            "json",
            str(audio),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    stream = json.loads(result.stdout)["streams"][0]
    assert stream["codec_name"] == "pcm_s16le"
    assert stream["sample_rate"] == "16000"
    assert stream["channels"] == 1
