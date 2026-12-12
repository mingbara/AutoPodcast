"""Offline tests of the ASR boundary using deterministic synthetic backends."""

import subprocess
import sys
import traceback
import wave
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

import autopodcast.speech.asr as asr
from autopodcast.media.audio import decode_pcm
from autopodcast.speech.asr import (
    ASRBackendError,
    ASRInputError,
    ASRResultError,
    ASRSegment,
    transcribe_pcm,
)
from autopodcast.speech.transcript import Transcript


@dataclass
class FakeBackend:
    model_id: str = "synthetic-fake"
    segments: Sequence[ASRSegment] = ()
    calls: list[bytes] = field(default_factory=list)

    def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
        self.calls.append(pcm)
        return self.segments


def run_backend(backend: FakeBackend, pcm: bytes = bytes(32000)) -> Transcript:
    return transcribe_pcm(pcm, backend, episode_id="ep-1", transcript_id="tr-1")


def test_mixed_language_transcript_round_trip_and_segment_order() -> None:
    backend = FakeBackend(
        segments=(ASRSegment(0, 500, "今天討論 AI。"), ASRSegment(500, 1000, "Hello 世界!"))
    )
    pcm = bytes(32000)
    transcript = run_backend(backend, pcm)
    assert backend.calls == [pcm]
    assert (transcript.episode_id, transcript.transcript_id, transcript.asr_model) == (
        "ep-1",
        "tr-1",
        "synthetic-fake",
    )
    assert [segment.id for segment in transcript.segments] == ["segment-1", "segment-2"]
    assert [(s.start_ms, s.end_ms, s.raw_text) for s in transcript.segments] == [
        (0, 500, "今天討論 AI。"),
        (500, 1000, "Hello 世界!"),
    ]
    assert all(
        s.speaker is None and s.cleaned_text is None and s.words == [] for s in transcript.segments
    )
    assert Transcript.model_validate_json(transcript.model_dump_json()) == transcript


def test_no_speech_is_valid_and_does_not_invent_text() -> None:
    assert run_backend(FakeBackend()).segments == []


def test_overlapping_segments_with_ordered_starts_are_allowed() -> None:
    backend = FakeBackend(segments=(ASRSegment(0, 800, "one"), ASRSegment(200, 900, "two")))
    assert len(run_backend(backend).segments) == 2


@pytest.mark.parametrize("pcm", [b"", b"\x00", bytearray(2), None, "not pcm"])
def test_invalid_pcm_is_rejected_before_backend(pcm: Any) -> None:
    backend = FakeBackend()
    with pytest.raises(ASRInputError):
        run_backend(backend, pcm)
    assert not backend.calls


@pytest.mark.parametrize("reported_length", [2, 100])
def test_pcm_subclass_cannot_override_size_validation(reported_length: int) -> None:
    class MisreportedPCM(bytes):
        def __len__(self) -> int:
            return reported_length

    backend = FakeBackend()
    with pytest.raises(ASRInputError):
        run_backend(backend, MisreportedPCM(bytes(8)))
    assert not backend.calls


def test_pcm_size_limit_is_checked_before_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FakeBackend()
    monkeypatch.setattr(asr, "MAX_PCM_BYTES", 4)
    with pytest.raises(ASRInputError):
        run_backend(backend, bytes(6))
    assert not backend.calls


@pytest.mark.parametrize(
    "episode_id,transcript_id", [(" ", "x"), ("x", ""), ("x", "\ud800"), (None, "x")]
)
def test_bad_transcript_identifiers_are_rejected_before_backend(
    episode_id: Any, transcript_id: Any
) -> None:
    backend = FakeBackend()
    with pytest.raises(ASRInputError):
        transcribe_pcm(bytes(2), backend, episode_id=episode_id, transcript_id=transcript_id)
    assert not backend.calls


@pytest.mark.parametrize("model_id", ["", " ", "\ud800", None])
def test_bad_model_identifier_is_rejected_before_transcription(model_id: Any) -> None:
    backend = FakeBackend(model_id=model_id)
    with pytest.raises(ASRBackendError):
        run_backend(backend)
    assert not backend.calls


@pytest.mark.parametrize(
    "segments",
    [
        [ASRSegment(-1, 10, "x")],
        [ASRSegment(20, 19, "x")],
        [ASRSegment(0, 1001, "x")],
        [ASRSegment(100, 200, "x"), ASRSegment(99, 200, "y")],
        [ASRSegment(True, 1, "x")],
        [ASRSegment(cast(Any, 0.5), 1, "x")],
        [ASRSegment(0, 1, cast(Any, None))],
        [ASRSegment(0, 1, "\ud800")],
        [object()],
    ],
)
def test_invalid_backend_segments_are_rejected(segments: Any) -> None:
    with pytest.raises(ASRResultError):
        run_backend(FakeBackend(segments=segments))


def test_fractional_millisecond_audio_boundary() -> None:
    # 33 bytes would be a partial sample; 34 bytes is 1.0625 ms.
    assert run_backend(FakeBackend(segments=(ASRSegment(0, 1, "x"),)), bytes(34)).segments
    with pytest.raises(ASRResultError):
        run_backend(FakeBackend(segments=(ASRSegment(0, 2, "x"),)), bytes(34))


def test_identifier_length_is_bounded_before_transcription(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr, "MAX_IDENTIFIER_CHARS", 3)
    backend = FakeBackend(model_id="abc")
    assert transcribe_pcm(bytes(2), backend, episode_id="abc", transcript_id="x")
    backend.calls.clear()
    with pytest.raises(ASRInputError):
        transcribe_pcm(bytes(2), backend, episode_id="abcd", transcript_id="x")
    assert not backend.calls
    backend.model_id = "abcd"
    with pytest.raises(ASRBackendError):
        transcribe_pcm(bytes(2), backend, episode_id="abc", transcript_id="x")
    assert not backend.calls


def test_segment_and_total_text_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr, "MAX_SEGMENT_CHARS", 3)
    monkeypatch.setattr(asr, "MAX_TRANSCRIPT_CHARS", 4)
    exact = FakeBackend(segments=(ASRSegment(0, 1, "中文a"), ASRSegment(1, 2, "b")))
    assert len(run_backend(exact).segments) == 2
    with pytest.raises(ASRResultError):
        run_backend(FakeBackend(segments=(ASRSegment(0, 1, "abcd"),)))
    with pytest.raises(ASRResultError, match="too much"):
        run_backend(FakeBackend(segments=(ASRSegment(0, 1, "abc"), ASRSegment(1, 2, "de"))))


def test_segment_count_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr, "MAX_SEGMENTS", 1)
    backend = FakeBackend(segments=(ASRSegment(0, 1, "a"), ASRSegment(1, 2, "b")))
    with pytest.raises(ASRResultError, match="too many"):
        run_backend(backend)


def test_non_sequence_result_is_rejected() -> None:
    backend = FakeBackend(segments=iter([ASRSegment(0, 1, "x")]))  # type: ignore[arg-type]
    with pytest.raises(ASRResultError, match="sequence"):
        run_backend(backend)


def test_backend_error_is_sanitized_even_if_it_uses_our_error_type() -> None:
    class BrokenBackend(FakeBackend):
        def transcribe(self, pcm: bytes) -> Sequence[ASRSegment]:
            raise ASRResultError("private transcript sentinel")

    with pytest.raises(ASRBackendError) as error:
        run_backend(BrokenBackend())
    assert "private transcript sentinel" not in "".join(traceback.format_exception(error.value))


def test_contract_does_not_launch_a_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        pytest.fail("ASR contract must not launch subprocesses")

    monkeypatch.setattr(subprocess, "Popen", fail)
    assert run_backend(FakeBackend()).segments == []


@pytest.mark.skipif(sys.platform != "linux", reason="FFmpeg helper is Linux-only")
def test_synthetic_audio_decoding_connects_to_fake_backend(tmp_path: Path) -> None:
    path = tmp_path / "synthetic.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(bytes(3200))
    pcm = decode_pcm(path)
    backend = FakeBackend(segments=(ASRSegment(0, 100, "測試 Test"),))
    transcript = run_backend(backend, pcm)
    assert transcript.segments[0].raw_text == "測試 Test"
    assert backend.calls == [bytes(3200)]
