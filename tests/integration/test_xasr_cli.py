"""Opt-in real local X-ASR smoke test; no model or media downloads."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.speech.transcript import Transcript
from autopodcast.speech.xasr import MODEL_ID


@pytest.mark.benchmark
def test_consented_local_xasr_cli() -> None:
    """Exercise the actual adapter with explicitly authorized local input."""
    model_dir = os.environ.get("AUTOPODCAST_XASR_MODEL_DIR")
    audio_file = os.environ.get("AUTOPODCAST_XASR_AUDIO")
    if os.environ.get("AUTOPODCAST_XASR_CONSENT") != "1" or not model_dir or not audio_file:
        pytest.fail("Real X-ASR smoke test requires explicit local audio consent and paths")
    source = Path(audio_file)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    # No private audio or transcript is retained in pytest's shared tmp_path tree.
    with tempfile.TemporaryDirectory(prefix="autopodcast-xasr-smoke-") as temp:
        root = Path(temp)
        output = root / "transcript.json"
        result = CliRunner().invoke(
            app,
            [
                "transcribe",
                str(source),
                "--model-dir",
                model_dir,
                "--output",
                str(output),
                "--data-dir",
                str(root / "data"),
            ],
        )
        assert result.exit_code == 0, "Real X-ASR CLI invocation failed"
        metadata = json.loads(result.stdout)
        assert metadata["audio_sha256"] == before
        transcript = Transcript.model_validate_json(output.read_text(encoding="utf-8"))
        assert transcript.asr_model == MODEL_ID
        assert transcript.episode_id == f"sha256:{before}"
        assert transcript.segments
        assert all(
            segment.start_ms % 20_000 == 0
            and segment.start_ms <= segment.end_ms <= segment.start_ms + 20_000
            and segment.raw_text.strip()
            and not segment.words
            for segment in transcript.segments
        )
        assert all(segment.raw_text not in result.output for segment in transcript.segments)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
