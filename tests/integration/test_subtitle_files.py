"""Exercise the local CLI and probe the actual files it publishes."""

import json
import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from autopodcast.cli import app


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "transcript.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "episode_id": "episode",
                "transcript_id": "transcript",
                "asr_model": "fake",
                "segments": [
                    {"id": "two", "start_ms": 3700002, "end_ms": 3701502, "raw_text": "English"},
                    {
                        "id": "one",
                        "start_ms": 120,
                        "end_ms": 1015,
                        "raw_text": "今天 AI & reliability",
                        "cleaned_text": "do not show this",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def run(source: Path, output: Path, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["subtitles", str(source), "--output", str(output)])
    assert result.exit_code == code, (result.output, result.exception)
    if code:
        assert not result.stdout
        assert result.stderr.startswith("Subtitle export failed:")
        return result.stderr
    assert not result.stderr
    assert json.loads(result.stdout) == {"output": str(output)}
    return result.stdout


@pytest.mark.parametrize("suffix", ["srt", "vtt"])
def test_exports_raw_text_and_original_times(source: Path, suffix: str) -> None:
    original = source.read_bytes()
    output = source.with_suffix(f".{suffix}")
    assert "reliability" not in run(source, output)
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    text = output.read_text(encoding="utf-8")
    separator, amp = (",", "&") if suffix == "srt" else (".", "&amp;")
    assert f"00:00:00{separator}120 --> 00:00:01{separator}015\n今天 AI {amp} reliability" in text
    assert text.index("reliability") < text.index("English")
    assert "do not show" not in text
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_packets",
            "-show_entries",
            "packet=pts_time,duration_time",
            "-of",
            "json",
            str(output),
        ],
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert [(p["pts_time"], p["duration_time"]) for p in json.loads(probe.stdout)["packets"]] == [
        ("0.120000", "0.895000"),
        ("3700.002000", "1.500000"),
    ]
    assert "already exists" in run(source, output, 1)
    assert output.read_text() == text and source.read_bytes() == original


def test_ffmpeg_decodes_long_utf8_srt_text_without_losing_characters(source: Path) -> None:
    # The leading ASCII byte places a Chinese character across FFmpeg's old
    # implicit byte split. A second long line exercises four-byte characters.
    long_line = "x" + "中" * 1370 + "bcd"
    assert len(long_line.encode()) == 4114
    cue = long_line + "\n" + "界🙂" * 1500 + "尾"
    payload = json.loads(source.read_bytes())
    payload["segments"][1].update(raw_text=cue, end_ms=1020)
    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    original = source.read_bytes()
    output = source.with_suffix(".srt")
    run(source, output)
    rendered = output.read_text(encoding="utf-8").split("\n\n")
    cue_lines = rendered[0].splitlines()[2:]
    assert len(cue_lines) > 2 and max(len(line.encode()) for line in cue_lines) <= 4000
    decoded = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(output),
            "-c:s",
            "srt",
            "-f",
            "srt",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    assert not decoded.stderr
    first, second = decoded.stdout.decode("utf-8").rstrip("\n").split("\n\n")
    idx, times, *lines = first.splitlines()
    assert idx == "1" and times == "00:00:00,120 --> 00:00:01,020"
    assert lines == cue_lines
    assert "".join(lines) == cue.replace("\n", "")
    assert second.splitlines() == ["2", "01:01:40,002 --> 01:01:41,502", "English"]
    assert source.read_bytes() == original


def test_wrapping_cannot_insert_a_blank_srt_line(source: Path) -> None:
    payload = json.loads(source.read_bytes())
    payload["segments"][1]["raw_text"] = "前" + " " * 8000 + "後"
    source.write_text(json.dumps(payload), encoding="utf-8")
    output = source.with_suffix(".srt")
    assert "without splitting a cue" in run(source, output, 1)
    assert not output.exists()
    run(source, source.with_suffix(".vtt"))


def test_unsafe_srt_text_can_be_exported_to_vtt(source: Path) -> None:
    obj = json.loads(source.read_bytes())
    obj["segments"][0]["raw_text"] = "<i>literal</i> & text"
    source.write_text(json.dumps(obj))
    before = source.read_bytes()
    assert "unsupported markup" in run(source, source.with_suffix(".srt"), 1)
    assert not source.with_suffix(".srt").exists()
    run(source, source.with_suffix(".vtt"))
    assert "&lt;i&gt;literal&lt;/i&gt; &amp; text" in source.with_suffix(".vtt").read_text()
    assert source.read_bytes() == before


@pytest.mark.parametrize(
    "kind",
    [
        "bad-json",
        "unicode",
        "duplicate",
        "oversized",
        "blank",
        "empty",
        "zero",
        "ass",
        "control",
        "schema",
    ],
)
def test_rejects_invalid_input_without_a_file(source: Path, kind: str) -> None:
    obj = json.loads(source.read_bytes())
    cases: dict[str, Callable[[], object]] = {
        "blank": lambda: obj["segments"][0].update(raw_text=" \n\t"),
        "empty": lambda: obj.update(segments=[]),
        "zero": lambda: obj["segments"][0].update(end_ms=obj["segments"][0]["start_ms"]),
        "ass": lambda: obj["segments"][0].update(raw_text=r"{\an8}secret"),
        "control": lambda: obj["segments"][0].update(raw_text="secret\x1b"),
        "schema": lambda: obj.update(schema_version="2.0"),
        "unicode": lambda: obj["segments"][0].update(raw_text="secret\ud800"),
    }
    if kind == "bad-json":
        source.write_bytes(b'{"secret":')
    elif kind == "duplicate":
        source.write_bytes(b'{"schema_version":"1.0",' + source.read_bytes()[1:])
    elif kind == "oversized":
        with source.open("wb") as file:
            file.truncate(8 * 1024 * 1024 + 1)
    else:
        cases[kind]()
        source.write_text(json.dumps(obj))
    before = source.read_bytes()
    assert "secret" not in run(source, source.with_suffix(".vtt"), 1)
    assert list(source.parent.iterdir()) == [source] and source.read_bytes() == before


def test_paths_do_not_replace_files_or_follow_source_symlinks(source: Path) -> None:
    output = source.with_suffix(".srt")
    output.symlink_to(source.parent / "nonexistent")
    assert "exists" in run(source, output, 1)
    assert output.is_symlink() and not output.exists()
    alias = source.with_name("alias.json")
    alias.symlink_to(source)
    assert "Cannot read transcript" in run(alias, source.with_suffix(".vtt"), 1)
    assert "end in .srt or .vtt" in run(source, source, 1)
    assert "parent directory" in run(source, source.parent / "missing" / "output.srt", 1)


def test_source_fifo_is_not_read(source: Path) -> None:
    fifo = source.with_name("source.fifo")
    os.mkfifo(fifo)
    output = source.with_suffix(".srt")
    assert "not a regular file" in run(fifo, output, 1)
    assert not output.exists()


@pytest.mark.parametrize("conflict", [True, False])
def test_failed_publication_cleans_temporary_and_never_overwrites(
    source: Path, monkeypatch: pytest.MonkeyPatch, conflict: bool
) -> None:
    output = source.with_suffix(".srt")

    def fail(temp: Path, destination: Path) -> None:
        assert temp.read_bytes().endswith(b"English\n")
        assert destination == output
        if conflict:
            destination.write_text("another writer")
            raise FileExistsError("private details")
        raise OSError("private details")

    monkeypatch.setattr(os, "link", fail)
    error = run(source, output, 1)
    assert "private details" not in error
    assert set(source.parent.iterdir()) == ({source, output} if conflict else {source})
    if conflict:
        assert "already exists" in error and output.read_text() == "another writer"
