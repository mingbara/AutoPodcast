"""Pinned local multilingual Whisper small INT8 ONNX adapter."""

from pathlib import Path

from autopodcast.speech.sherpa_backend import WindowedSherpaBackend

MODEL_ID = "sherpa-onnx/whisper-small-int8-8f3c18b358db"
MODEL_FILES = {
    "small-encoder.int8.onnx": "4cbe7b22fa9026b843b60a68640c747de05bafb1a11b57edc0e66c232d9f33a9",
    "small-decoder.int8.onnx": "acad50b5c782696e91b55914cc5ab4f756f1532f76e22aa6fc615f39fb69a8ee",
    "small-tokens.txt": "b34b360dbb493e781e479794586d661700670d65564001f23024971d1f2fa126",
}


class WhisperSmallBackend(WindowedSherpaBackend):
    """Optional CPU recognizer; language detection runs separately for each window."""

    model_id = MODEL_ID
    checkpoint_key = "whisper-small-int8-8f3c18b358db-sherpa-1.13.8-cpu-greedy-auto-threads2-v1"

    def __init__(self, model_dir: Path) -> None:
        super().__init__(
            model_dir,
            MODEL_FILES,
            "Whisper small",
            "from_whisper",
            encoder=str(model_dir / "small-encoder.int8.onnx"),
            decoder=str(model_dir / "small-decoder.int8.onnx"),
            tokens=str(model_dir / "small-tokens.txt"),
            language="",
            task="transcribe",
            enable_token_timestamps=False,
            enable_segment_timestamps=False,
        )
