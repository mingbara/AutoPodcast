"""Tests for the transcript interchange boundary; no ASR model is required."""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

from autopodcast.speech.transcript import Transcript


@pytest.fixture
def transcript_data() -> dict[str, Any]:
    path = Path(__file__).parents[1] / "fixtures" / "transcript-v1.json"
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


@pytest.mark.parametrize("number", ["1e400", "-1e400", "NaN", "Infinity", "-Infinity"])
def test_rejects_non_finite_numbers_in_nested_json_word_metadata(
    transcript_data: dict[str, Any], number: str
) -> None:
    transcript_data["segments"][0]["words"] = [{"metadata": {"values": ["PLACEHOLDER"]}}]
    encoded = json.dumps(transcript_data).replace('"PLACEHOLDER"', number)
    with pytest.raises(ValidationError, match="finite"):
        Transcript.model_validate_json(encoded)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), object()])
def test_rejects_non_json_word_metadata_from_python(
    transcript_data: dict[str, Any], value: Any
) -> None:
    transcript_data["segments"][0]["words"] = [{"nested": [value]}]
    with pytest.raises(ValidationError):
        Transcript.model_validate(transcript_data)


def test_valid_nested_word_metadata_round_trips(transcript_data: dict[str, Any]) -> None:
    words = [{"text": "你好", "confidence": 0.97, "extra": {"values": [1, True, None, "AI"]}}]
    transcript_data["segments"][0]["words"] = words
    transcript = Transcript.model_validate_json(json.dumps(transcript_data))
    assert Transcript.model_validate_json(transcript.model_dump_json()).segments[0].words == words


def test_mutated_non_finite_metadata_cannot_be_serialized(transcript_data: dict[str, Any]) -> None:
    transcript_data["segments"][0]["words"] = [{"score": 0.5}]
    transcript = Transcript.model_validate(transcript_data)
    transcript.segments[0].words[0]["score"] = float("inf")
    with pytest.raises(PydanticSerializationError, match="finite"):
        transcript.model_dump_json()


def test_shared_word_metadata_is_allowed(transcript_data: dict[str, Any]) -> None:
    shared = [1, 2]
    transcript_data["segments"][0]["words"] = [{"first": shared, "second": shared}]
    transcript = Transcript.model_validate(transcript_data)
    assert Transcript.model_validate_json(transcript.model_dump_json()).segments[0].words == [
        {"first": [1, 2], "second": [1, 2]}
    ]


def test_non_string_metadata_keys_are_rejected(transcript_data: dict[str, Any]) -> None:
    transcript_data["segments"][0]["words"] = [{"nested": {42: "value"}}]
    with pytest.raises(ValidationError, match="keys must be strings"):
        Transcript.model_validate(transcript_data)


def test_cyclic_word_metadata_is_rejected(transcript_data: dict[str, Any]) -> None:
    cycle: list[Any] = []
    cycle.append(cycle)
    transcript_data["segments"][0]["words"] = [{"nested": cycle}]
    with pytest.raises(ValidationError):
        Transcript.model_validate(transcript_data)


def test_corrections_do_not_replace_raw_text(transcript_data: dict[str, Any]) -> None:
    transcript_data["segments"][0]["cleaned_text"] = "Corrected text"
    segment = Transcript.model_validate(transcript_data).segments[0]
    assert segment.raw_text == "今天討論 AI Agent 的 reliability。"
    assert segment.cleaned_text == "Corrected text"
