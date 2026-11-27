"""Deterministic subtitle generation from synthetic transcripts."""

import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from autopodcast.captions import render_srt, render_vtt
from autopodcast.transcript import Transcript


@pytest.fixture
def transcript() -> Transcript:
    return Transcript.model_validate(
        {
            "schema_version": "1.0",
            "episode_id": "ep_001",
            "transcript_id": "tr_001",
            "asr_model": "fixture",
            "segments": [
                {
                    "id": "later",
                    "start_ms": 3_661_002,
                    "end_ms": 3_665_000,
                    "raw_text": "中英文 AI & <example>",
                    "cleaned_text": "must not replace raw text",
                },
                {"id": "earlier", "start_ms": 12, "end_ms": 1_010, "raw_text": "Hello"},
            ],
        }
    )


def test_srt_renders_raw_text_in_time_order(transcript: Transcript) -> None:
    assert render_srt(transcript) == (
        "1\n00:00:00,012 --> 00:00:01,010\nHello\n\n"
        "2\n01:01:01,002 --> 01:01:05,000\n中英文 AI &amp; &lt;example&gt;\n"
    )
    assert transcript.segments[0].id == "later"  # no in-place sorting


def test_webvtt_escapes_cue_markup(transcript: Transcript) -> None:
    assert render_vtt(transcript) == (
        "WEBVTT\n\n00:00:00.012 --> 00:00:01.010\nHello\n\n"
        "01:01:01.002 --> 01:01:05.000\n中英文 AI &amp; &lt;example&gt;\n"
    )


def test_blank_lines_cannot_terminate_a_cue(transcript: Transcript) -> None:
    transcript.segments[1].raw_text = "one\r\n\r\n2\r00:00:00.000 --> 00:00:05.000\r\ntext"
    text = render_vtt(transcript)
    assert "one\n2\n00:00:00.000 --&gt; 00:00:05.000\ntext\n\n" in text
    assert "one\n2\n00:00:00.000 --&gt; 00:00:05.000\ntext\n\n" in render_srt(transcript)


def test_empty_transcript_has_empty_srt_and_valid_vtt_header(transcript: Transcript) -> None:
    transcript.segments.clear()
    assert render_srt(transcript) == ""
    assert render_vtt(transcript) == "WEBVTT\n\n"


def test_over_100_hours_and_overlapping_segments(transcript: Transcript) -> None:
    transcript.segments[0].start_ms = 360_000_000
    transcript.segments[0].end_ms = 360_001_000
    transcript.segments[1].start_ms = 360_000_000
    transcript.segments[1].end_ms = 360_000_500
    result = render_srt(transcript)
    assert "100:00:00,000 --> 100:00:01,000" in result
    assert "100:00:00,000 --> 100:00:00,500" in result
    assert result.index("中英文") < result.index("Hello")


@pytest.mark.parametrize("text", ["", " \n\t", "bad\x00text", "bad\x1btext", "bad\x7ftext"])
def test_unrepresentable_text_is_rejected(transcript: Transcript, text: str) -> None:
    transcript.segments[0].raw_text = text
    with pytest.raises(ValueError):
        render_srt(transcript)
    with pytest.raises(ValueError):
        render_vtt(transcript)


def test_zero_duration_cue_is_rejected(transcript: Transcript) -> None:
    transcript.segments[0].end_ms = transcript.segments[0].start_ms
    with pytest.raises(ValueError, match="later"):
        render_vtt(transcript)


def test_mutated_invalid_transcript_is_revalidated(transcript: Transcript) -> None:
    transcript.segments[0].start_ms = -1
    with pytest.raises(ValidationError):
        render_srt(transcript)


def test_ffmpeg_parses_untrusted_srt_cue_as_one_literal_cue(
    transcript: Transcript, tmp_path: Path
) -> None:
    transcript.segments = transcript.segments[:1]
    transcript.segments[
        0
    ].raw_text = "<i>literal</i> & text\n\n2\n00:00:00,000 --> 00:00:05,000\nextra"
    path = tmp_path / "untrusted.srt"
    path.write_text(render_srt(transcript), encoding="utf-8")
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "srt", "-i", str(path), "-f", "webvtt", "-"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert result.stdout.count(" --> ") == 1
    assert "&lt;i&gt;literal&lt;/i&gt; &amp; text" in result.stdout
    assert "00:00:00,000 --&gt; 00:00:05,000" in result.stdout


@pytest.mark.parametrize(("render", "format_name"), [(render_srt, "srt"), (render_vtt, "webvtt")])
def test_ffprobe_reads_generated_cue_times(
    transcript: Transcript, tmp_path: Path, render: object, format_name: str
) -> None:
    # Avoid markup-specific player behavior when checking the container parser.
    transcript.segments[0].raw_text = "世界"
    assert callable(render)
    path = tmp_path / f"fixture.{format_name}"
    path.write_text(render(transcript), encoding="utf-8")
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-f",
            format_name,
            "-show_packets",
            "-show_entries",
            "packet=pts_time,duration_time",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    packets = json.loads(result.stdout)["packets"]
    assert len(packets) == 2
    assert float(packets[0]["pts_time"]) == pytest.approx(0.012)
    assert float(packets[1]["pts_time"]) == pytest.approx(3661.002)
