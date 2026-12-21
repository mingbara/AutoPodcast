"""Pinned local X-ASR adapter for the model-independent ASR contract."""

from pathlib import Path

from autopodcast.speech.sherpa_backend import WindowedSherpaBackend

MODEL_ID = "sherpa-onnx/x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03"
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


class XASRBackend(WindowedSherpaBackend):
    """Default CPU model for Mandarin, English and mixed speech."""

    model_id = MODEL_ID
    # Bump this value whenever model files, runtime or inference settings change.
    checkpoint_key = "xasr-2026-06-03-sherpa-1.13.8-cpu-greedy-threads2-v1"

    def __init__(self, model_dir: Path) -> None:
        super().__init__(
            model_dir,
            MODEL_FILES,
            "X-ASR",
            "from_transducer",
            encoder=str(model_dir / "encoder-epoch-99-avg-1.int8.onnx"),
            decoder=str(model_dir / "decoder-epoch-99-avg-1.onnx"),
            joiner=str(model_dir / "joiner-epoch-99-avg-1.int8.onnx"),
            tokens=str(model_dir / "tokens.txt"),
        )
