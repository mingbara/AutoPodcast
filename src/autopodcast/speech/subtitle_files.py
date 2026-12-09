"""Derive a local subtitle file without modifying the original transcript."""

import os
from pathlib import Path

from pydantic import ValidationError

from autopodcast.speech.captions import render_srt, render_vtt
from autopodcast.speech.transcript import Transcript
from autopodcast.storage.artifacts import publish_new_file
from autopodcast.storage.json_input import TRANSCRIPT_JSON_LIMIT, parse_json, read_bounded


class SubtitleFileError(ValueError):
    """Safe diagnostic for subtitle output failures."""


def write_subtitles(source: Path, output: Path, *, reuse: bool = False) -> None:
    """Render one format; only reuse an exact match when explicitly requested."""
    suffix = output.suffix.lower()
    if suffix not in (".srt", ".vtt"):
        raise SubtitleFileError("Output must end in .srt or .vtt")
    if not output.parent.is_dir():
        raise SubtitleFileError("Output parent directory must already exist")
    if not reuse and os.path.lexists(output):
        raise SubtitleFileError("Output already exists; choose a new path")
    transcript = parse_json(Transcript, read_bounded(source, TRANSCRIPT_JSON_LIMIT))
    if not transcript.segments:
        raise SubtitleFileError("Transcript has no subtitle cues")
    render = render_srt if suffix == ".srt" else render_vtt
    try:
        contents = render(transcript).encode("utf-8")
    except (ValidationError, UnicodeError):
        raise SubtitleFileError("Transcript cannot be rendered as subtitles") from None
    except ValueError as exc:
        # Renderers' cue errors describe the unsupported feature, not the payload.
        raise SubtitleFileError(str(exc)) from None
    try:
        publish_new_file(output, contents)
    except FileExistsError:
        if reuse:
            if read_bounded(output, len(contents)) == contents:
                return
            raise SubtitleFileError("Existing subtitle does not match the transcript") from None
        raise SubtitleFileError("Output already exists; choose a new path") from None
