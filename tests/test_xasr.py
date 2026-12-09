"""X-ASR adapter tests with small fake models and an injected fake runtime."""

import hashlib
import importlib
import json
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

import autopodcast.speech.sherpa_backend as sherpa_backend
import autopodcast.speech.whisper_asr as whisper
import autopodcast.speech.xasr as xasr
from autopodcast.cli import app
from autopodcast.speech.asr import ASRBackendError, transcribe_pcm


def fake_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, adapter: str = "xasr") -> None:
    module = xasr if adapter == "xasr" else whisper
    expected = {}
    for name in module.MODEL_FILES:
        content = f"synthetic {name}".encode()
        (tmp_path / name).write_bytes(content)
        expected[name] = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(module, "MODEL_FILES", expected)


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

    def transducer(*, joiner: str, **kwargs: Any) -> FakeRecognizer:
        assert "language" not in kwargs
        calls.append({"factory": "transducer", "joiner": joiner, **kwargs})
        return recognizer

    def whisper_factory(*, language: str, task: str, **kwargs: Any) -> FakeRecognizer:
        assert "joiner" not in kwargs
        calls.append({"factory": "whisper", "language": language, "task": task, **kwargs})
        return recognizer

    fake_numpy = SimpleNamespace(float32="float32", frombuffer=lambda raw, dtype: FakeSamples(raw))
    runtime = SimpleNamespace(
        OfflineRecognizer=SimpleNamespace(from_transducer=transducer, from_whisper=whisper_factory)
    )
    monkeypatch.setattr(sherpa_backend, "version", lambda _: sherpa_backend.RUNTIME_VERSION)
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


def test_asr_check_runs_only_synthetic_pcm_and_prints_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    recognizer = FakeRecognizer(["private sentinel"])
    calls = install_fake_runtime(monkeypatch, recognizer)
    entries = sorted(tmp_path.iterdir())
    result = CliRunner().invoke(app, ["asr-check", "--model-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "model": xasr.MODEL_ID,
        "sherpa_onnx_version": sherpa_backend.RUNTIME_VERSION,
        "synthetic_pcm_ms": 1000,
        "status": "passed",
    }
    assert not result.stderr and "private sentinel" not in result.output
    assert len(calls) == len(recognizer.streams) == 1
    assert recognizer.streams[0].samples is not None
    assert recognizer.streams[0].samples.raw == bytes(32_000)
    assert sorted(tmp_path.iterdir()) == entries


def test_asr_check_fails_before_native_init_for_invalid_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    (tmp_path / "tokens.txt").write_text("private sentinel", encoding="utf-8")
    recognizer = FakeRecognizer([])
    calls = install_fake_runtime(monkeypatch, recognizer)
    result = CliRunner().invoke(app, ["asr-check", "--model-dir", str(tmp_path)])
    assert result.exit_code == 1 and not result.stdout
    assert "verification failed" in result.stderr and "private sentinel" not in result.output
    assert not calls and not recognizer.streams


def test_transcribe_with_explicit_whisper_preserves_xasr_and_rejects_its_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    fake_models(tmp_path, monkeypatch, "whisper")
    recognizer = FakeRecognizer(["X-ASR raw", " Whisper 原始文字 ", ""])
    calls = install_fake_runtime(monkeypatch, recognizer)
    source = tmp_path / "source.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(32000))
    runner = CliRunner()
    args = [
        "transcribe",
        str(source),
        "--model-dir",
        str(tmp_path),
        "--data-dir",
        str(tmp_path / "data"),
    ]
    xasr_out = tmp_path / "first.json"
    out = tmp_path / "second.json"
    checkpoint = tmp_path / "checkpoint.json"
    result = runner.invoke(app, [*args, "--output", str(xasr_out), "--checkpoint", str(checkpoint)])
    assert result.exit_code == 0, result.output
    before = xasr_out.read_bytes()
    previous = json.loads(before)
    assert previous["asr_model"] == xasr.MODEL_ID and calls[0]["factory"] == "transducer"
    saved = checkpoint.read_bytes()
    with_whisper = [*args, "--output", str(out), "--model", "whisper-small"]
    result = runner.invoke(app, [*with_whisper, "--checkpoint", str(checkpoint)])
    assert result.exit_code == 1 and "do not match" in result.stderr
    assert checkpoint.read_bytes() == saved and not out.exists()
    assert len(recognizer.streams) == 1
    result = runner.invoke(app, with_whisper)
    assert result.exit_code == 0, result.output
    transcript = json.loads(out.read_bytes())
    assert transcript["asr_model"] == whisper.MODEL_ID
    assert transcript["episode_id"] == previous["episode_id"]
    assert transcript["transcript_id"] != previous["transcript_id"]
    [segment] = transcript["segments"]
    assert (segment["start_ms"], segment["end_ms"], segment["raw_text"]) == (
        0,
        1000,
        " Whisper 原始文字 ",
    )
    assert segment["words"] == [] and xasr_out.read_bytes() == before
    assert len(calls) == 3 and calls[2]["language"] == "" and calls[2]["task"] == "transcribe"
    assert not calls[2]["enable_token_timestamps"] and not calls[2]["enable_segment_timestamps"]
    check = runner.invoke(
        app, ["asr-check", "--model", "whisper-small", "--model-dir", str(tmp_path)]
    )
    assert check.exit_code == 0 and json.loads(check.stdout)["model"] == whisper.MODEL_ID
    assert [call["factory"] for call in calls] == ["transducer", "whisper", "whisper", "whisper"]


def test_explicit_whisper_with_only_xasr_files_does_not_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_models(tmp_path, monkeypatch)
    calls = install_fake_runtime(monkeypatch, FakeRecognizer([]))
    result = CliRunner().invoke(
        app, ["asr-check", "--model", "whisper-small", "--model-dir", str(tmp_path)]
    )
    assert result.exit_code == 1 and "Whisper small model files are unavailable" in result.stderr
    assert not calls


def test_wrong_runtime_version_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_models(tmp_path, monkeypatch)
    monkeypatch.setattr(sherpa_backend, "version", lambda _: "0.0.0")
    with pytest.raises(ASRBackendError, match="Unsupported sherpa"):
        xasr.XASRBackend(tmp_path)
