"""Shared CPU inference for pinned, locally provisioned sherpa-onnx models."""

import hashlib
import importlib
import os
import stat
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from autopodcast.speech.asr import ASRBackendError, ASRSegment

RUNTIME_VERSION = "1.13.8"
_SAMPLE_RATE = 16_000
_BYTES_PER_MS = 32
_WINDOW_BYTES = 20 * _SAMPLE_RATE * 2


def _verify_model(directory: Path, files: dict[str, str], label: str) -> None:
    """Check the pinned export before opening it in the native runtime."""
    try:
        for name, expected in files.items():
            fd = os.open(directory / name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise ASRBackendError(f"{label} model files must be regular files")
                digest = hashlib.file_digest(stream, "sha256")
                after = os.fstat(stream.fileno())
                if (
                    digest.hexdigest() != expected
                    or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns
                ):
                    raise ASRBackendError(f"{label} model file verification failed")
    except OSError:
        raise ASRBackendError(f"{label} model files are unavailable") from None


class WindowedSherpaBackend:
    """Adapt a recognizer to raw text and 20-second input-window bounds."""

    def __init__(
        self, model_dir: Path, files: dict[str, str], label: str, factory: str, **options: object
    ) -> None:
        _verify_model(model_dir, files, label)
        try:
            if version("sherpa-onnx") != RUNTIME_VERSION:
                raise ASRBackendError("Unsupported sherpa-onnx version")
            runtime = importlib.import_module("sherpa_onnx")
            self._numpy = importlib.import_module("numpy")
            self._recognizer: Any = getattr(runtime.OfflineRecognizer, factory)(
                num_threads=2,
                provider="cpu",
                decoding_method="greedy_search",
                debug=False,
                **options,
            )
        except (ImportError, PackageNotFoundError):
            raise ASRBackendError("Install the optional sherpa runtime") from None
        except ASRBackendError:
            raise
        except Exception:
            raise ASRBackendError(f"Cannot initialize the {label} runtime") from None

    def transcribe(self, pcm: bytes) -> list[ASRSegment]:
        segments: list[ASRSegment] = []
        for start in range(0, len(pcm), _WINDOW_BYTES):
            window = pcm[start : start + _WINDOW_BYTES]
            samples = self._numpy.frombuffer(window, dtype="<i2").astype(self._numpy.float32)
            samples /= 32768
            stream = self._recognizer.create_stream()
            stream.accept_waveform(_SAMPLE_RATE, samples)
            self._recognizer.decode_stream(stream)
            text = stream.result.text
            if text.strip():
                segments.append(
                    ASRSegment(start // _BYTES_PER_MS, (start + len(window)) // _BYTES_PER_MS, text)
                )
        return segments
