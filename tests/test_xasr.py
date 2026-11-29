"""X-ASR adapter tests with small fake models and an injected fake runtime."""

import hashlib
import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import autopodcast.xasr as xasr
from autopodcast.asr import ASRBackendError, transcribe_pcm


def fake_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    expected = {}
    for name in xasr.MODEL_FILES:
        content = f"synthetic {name}".encode()
        (tmp_path / name).write_bytes(content)
        expected[name] = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(xasr, "MODEL_FILES", expected)


class FakeSamples:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def astype(self, dtype: object) -> "FakeSamples":
        assert dtype == "float32"
        return self

    def __itruediv__(self, value: int) -> "FakeSamples":
        assert value == 32768
        return self


class FakeStream:
    def __init__(self, text: str) -> None:
        self.result = SimpleNamespace(text=text)
        self.samples: FakeSamples | None = None

    def accept_waveform(self, sample_rate: int, samples: FakeSamples) -> None:
        assert sample_rate == 16000
        self.samples = samples


class FakeRecognizer:
    def __init__(self, texts: list[str]) -> None:
        self.texts = iter(texts)
        self.streams: list[FakeStream] = []

    def create_stream(self) -> FakeStream:
        stream = FakeStream(next(self.texts))
        self.streams.append(stream)
        return stream

    def decode_stream(self, stream: FakeStream) -> None:
        assert stream.samples is not None


def install_fake_runtime(
    monkeypatch: pytest.MonkeyPatch, recognizer: FakeRecognizer
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def factory(**kwargs: Any) -> FakeRecognizer:
        calls.append(kwargs)
        return recognizer

    fake_numpy = SimpleNamespace(float32="float32", frombuffer=lambda raw, dtype: FakeSamples(raw))
    runtime = SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_transducer=factory))
    monkeypatch.setattr(xasr, "version", lambda _: xasr.RUNTIME_VERSION)
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name: runtime if name == "sherpa_onnx" else fake_numpy,
    )
    return calls


def test_adapter_windows_audio_and_does_not_fabricate_word_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    recognizer = FakeRecognizer(["第一段 AI", " ", "tail"])
    calls = install_fake_runtime(monkeypatch, recognizer)
    backend = xasr.XASRBackend(tmp_path)
    pcm = bytes(40 * 32000 + 16000)
    transcript = transcribe_pcm(pcm, backend, episode_id="ep", transcript_id="tr")
    assert transcript.asr_model == xasr.MODEL_ID
    assert [(s.start_ms, s.end_ms, s.raw_text) for s in transcript.segments] == [
        (0, 20000, "第一段 AI"),
        (40000, 40500, "tail"),
    ]
    assert all(not s.words for s in transcript.segments)
    assert [len(s.samples.raw) for s in recognizer.streams if s.samples is not None] == [
        640000,
        640000,
        16000,
    ]
    assert calls[0]["provider"] == "cpu"
    assert calls[0]["decoding_method"] == "greedy_search"
    assert calls[0]["num_threads"] == 2
    assert "hotwords_file" not in calls[0]


def test_model_integrity_is_checked_before_runtime_initialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    (tmp_path / "tokens.txt").write_text("tampered", encoding="utf-8")
    recognizer = FakeRecognizer([])
    calls = install_fake_runtime(monkeypatch, recognizer)
    with pytest.raises(ASRBackendError, match="verification failed"):
        xasr.XASRBackend(tmp_path)
    assert not calls


def test_model_symlink_and_missing_file_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    tokens = tmp_path / "tokens.txt"
    tokens.unlink()
    tokens.symlink_to(tmp_path / "decoder-epoch-99-avg-1.onnx")
    with pytest.raises(ASRBackendError, match="unavailable"):
        xasr.XASRBackend(tmp_path)
    tokens.unlink()
    with pytest.raises(ASRBackendError, match="unavailable"):
        xasr.XASRBackend(tmp_path)


def test_wrong_runtime_version_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_models(tmp_path, monkeypatch)
    monkeypatch.setattr(xasr, "version", lambda _: "0.0.0")
    with pytest.raises(ASRBackendError, match="Unsupported sherpa"):
        xasr.XASRBackend(tmp_path)
