"""Render raw transcript segments as subtitle documents without file I/O."""

from html import escape

from autopodcast.speech.transcript import Transcript

# Leave room below FFmpeg's SubRip input line buffer, including the newline.
_SRT_LINE_BYTES = 4000


def _timestamp(milliseconds: int, separator: str) -> str:
    seconds, fraction = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{fraction:03d}"


def _cue_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if any(ord(char) < 32 and char not in "\n\t" or ord(char) == 127 for char in text):
        raise ValueError("caption text contains unsupported control characters")
    # FFmpeg/libass may interpret braces or backslashes even in literal text.
    # SRT has no portable escape that preserves their visible representation.
    if any(char in text for char in "{}\\"):
        raise ValueError("caption text contains unsupported ASS markup characters")
    # Blank lines terminate a cue in both formats; never let raw text inject one.
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines:
        raise ValueError("caption text must not be blank")
    return "\n".join(lines)


def _segments(transcript: Transcript) -> list[tuple[int, int, str]]:
    # Pydantic models and nested fields are mutable: revalidate at the boundary.
    validated = Transcript.model_validate(transcript.model_dump())
    result: list[tuple[int, int, str]] = []
    for segment in validated.segments:
        if segment.end_ms <= segment.start_ms:
            raise ValueError("caption end must be later than its start")
        result.append((segment.start_ms, segment.end_ms, _cue_text(segment.raw_text)))
    return sorted(result, key=lambda segment: segment[0])


def _wrap_srt_text(text: str) -> str:
    wrapped: list[str] = []
    for line in text.split("\n"):
        encoded = line.encode("utf-8")
        start = 0
        while len(encoded) - start > _SRT_LINE_BYTES:
            end = start + _SRT_LINE_BYTES
            # A UTF-8 continuation byte cannot start the next line.
            while encoded[end] & 0xC0 == 0x80:
                end -= 1
            wrapped.append(encoded[start:end].decode("utf-8"))
            start = end
        wrapped.append(encoded[start:].decode("utf-8"))
    if any(not line.strip() for line in wrapped):
        raise ValueError("Too much whitespace to wrap SRT text without splitting a cue")
    return "\n".join(wrapped)


def render_srt(transcript: Transcript) -> str:
    """Render literal SRT text, rejecting markup with no portable escape."""
    cues = []
    for index, (start, end, text) in enumerate(_segments(transcript), start=1):
        # SRT players do not consistently decode entities, so escaping would
        # change visible text. Reject markup and timing arrows instead.
        if "<" in text or ">" in text:
            raise ValueError("SRT text contains unsupported markup or timing syntax")
        timing = f"{_timestamp(start, ',')} --> {_timestamp(end, ',')}"
        cues.append(f"{index}\n{timing}\n{_wrap_srt_text(text)}\n")
    return "\n".join(cues)


def render_vtt(transcript: Transcript) -> str:
    """Render raw text as WebVTT, escaping its cue-text markup."""
    cues = []
    for start, end, text in _segments(transcript):
        cues.append(
            f"{_timestamp(start, '.')} --> {_timestamp(end, '.')}\n{escape(text, quote=False)}\n"
        )
    return "WEBVTT\n\n" + "\n".join(cues)
