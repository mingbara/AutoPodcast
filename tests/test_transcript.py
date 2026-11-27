"""Tests for the transcript interchange boundary; no ASR model is required."""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from autopodcast.transcript import Transcript


@pytest.fixture
def transcript_data() -> dict[str, Any]:
    path = Path(__file__).parent / "fixtures" / "transcript-v1.json"
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def test_round_trip_preserves_mixed_language_and_times(transcript_data: dict[str, Any]) -> None:
    transcript = Transcript.model_validate(transcript_data)
    encoded = transcript.model_dump_json()
    assert Transcript.model_validate_json(encoded).model_dump() == transcript_data
    assert transcript.segments[0].raw_text == "今天討論 AI Agent 的 reliability。"
    assert transcript.segments[0].start_ms == 1500
    assert transcript.segments[0].end_ms == 8200


def test_json_schema_exposes_versioned_fields() -> None:
    schema = Transcript.model_json_schema()
    assert schema["properties"]["schema_version"]["const"] == "1.0"
    assert "segments" in schema["required"]
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize("version", ["2.0", "", None])
def test_rejects_unsupported_schema_version(transcript_data: dict[str, Any], version: Any) -> None:
    transcript_data["schema_version"] = version
    with pytest.raises(ValidationError):
        Transcript.model_validate(transcript_data)


@pytest.mark.parametrize("field", ["episode_id", "transcript_id", "asr_model"])
def test_rejects_blank_identifiers(transcript_data: dict[str, Any], field: str) -> None:
    transcript_data[field] = "  "
    with pytest.raises(ValidationError):
        Transcript.model_validate(transcript_data)


@pytest.mark.parametrize("start,end", [(-1, 100), (100, 99), (1.5, 10), (True, 10), ("1", 10)])
def test_rejects_invalid_millisecond_intervals(
    transcript_data: dict[str, Any], start: Any, end: Any
) -> None:
    transcript_data["segments"][0].update(start_ms=start, end_ms=end)
    with pytest.raises(ValidationError):
        Transcript.model_validate(transcript_data)


def test_rejects_duplicate_segment_ids(transcript_data: dict[str, Any]) -> None:
    transcript_data["segments"].append(dict(transcript_data["segments"][0]))
    with pytest.raises(ValidationError, match="segment IDs must be unique"):
        Transcript.model_validate(transcript_data)


def test_rejects_blank_segment_id_and_unknown_fields(transcript_data: dict[str, Any]) -> None:
    transcript_data["segments"][0]["id"] = " "
    transcript_data["unexpected"] = "value"
    with pytest.raises(ValidationError) as exc:
        Transcript.model_validate(transcript_data)
    assert len(exc.value.errors()) == 2


def test_corrections_do_not_replace_raw_text(transcript_data: dict[str, Any]) -> None:
    transcript_data["segments"][0]["cleaned_text"] = "Corrected text"
    segment = Transcript.model_validate(transcript_data).segments[0]
    assert segment.raw_text == "今天討論 AI Agent 的 reliability。"
    assert segment.cleaned_text == "Corrected text"
