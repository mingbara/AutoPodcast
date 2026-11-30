"""Local, pinned X-ASR adapter for the model-independent ASR contract.

Only trusted, locally provisioned model files are accepted. This adapter does
not download models or provide process isolation or an egress sandbox.
"""

import hashlib
import importlib
import os
import stat
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from autopodcast.asr import ASRBackendError, ASRSegment

MODEL_ID = "sherpa-onnx/x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03"
RUNTIME_VERSION = "1.13.8"
MODEL_FILES = {
    "encoder-epoch-99-avg-1.int8.onnx": (
        "7f6aa62056efd8af9da13e0faa81cd3f284d2fb2e3b63de56fd2dfd3450910dc"
    ),
    "decoder-epoch-99-avg-1.onnx": (
        "72f47405d3c1033bebccbef82f90071e7b4ba3e71b9c986f2b74244b25723aed"
    ),
    "joiner-epoch-99-avg-1.int8.onnx": (
        "aedb7fa697b2ab43f20499826fff7c997eea7d67db77be97769aeeeb726e63b3"
    ),
    "tokens.txt": "b818a60878b9aae978cbb8ad594acbd403d76d1af2e31ef4197c84e2dbdba27c",
}
_SAMPLE_RATE = 16_000
_BYTES_PER_MS = 32
_WINDOW_BYTES = 20 * _SAMPLE_RATE * 2


def _verify_model(directory: Path) -> None:
    """Check the pinned export without loading an arbitrary or partial model."""
    try:
        for name, expected in MODEL_FILES.items():
            fd = os.open(directory / name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise ASRBackendError("X-ASR model files must be regular files")
                digest = hashlib.sha256()
                while block := stream.read(1024 * 1024):
                    digest.update(block)
                after = os.fstat(stream.fileno())
                if (
                    digest.hexdigest() != expected
                    or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns
                ):
                    raise ASRBackendError("X-ASR model file verification failed")
    except OSError:
        raise ASRBackendError("X-ASR model files are unavailable") from None


class XASRBackend:
    """CPU X-ASR; each returned interval is an audio window, not a sentence."""

    model_id = MODEL_ID
    # Bump this value whenever model files, runtime or inference settings change.
    checkpoint_key = "xasr-2026-06-03-sherpa-1.13.8-cpu-greedy-threads2-v1"

    def __init__(self, model_dir: Path) -> None:
        _verify_model(model_dir)
        try:
            if version("sherpa-onnx") != RUNTIME_VERSION:
                raise ASRBackendError("Unsupported sherpa-onnx version")
            runtime = importlib.import_module("sherpa_onnx")
            self._numpy = importlib.import_module("numpy")
            self._recognizer: Any = runtime.OfflineRecognizer.from_transducer(
                encoder=str(model_dir / "encoder-epoch-99-avg-1.int8.onnx"),
                decoder=str(model_dir / "decoder-epoch-99-avg-1.onnx"),
                joiner=str(model_dir / "joiner-epoch-99-avg-1.int8.onnx"),
                tokens=str(model_dir / "tokens.txt"),
                num_threads=2,
                provider="cpu",
                decoding_method="greedy_search",
                debug=False,
            )
        except (ImportError, PackageNotFoundError):
            raise ASRBackendError("Install the optional sherpa runtime") from None
        except ASRBackendError:
            raise
        except Exception:
            raise ASRBackendError("Cannot initialize the X-ASR runtime") from None

    def transcribe(self, pcm: bytes) -> list[ASRSegment]:
        """Recognize non-overlapping 20 s windows, retaining raw text only."""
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
                    ASRSegment(
                        start_ms=start // _BYTES_PER_MS,
                        end_ms=(start + len(window)) // _BYTES_PER_MS,
                        raw_text=text,
                    )
                )
        return segments
