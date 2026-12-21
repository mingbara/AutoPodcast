"""Real fixture checks. Tests opt in to an already populated local dataset."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

import pytest
from pydantic import ValidationError

from autopodcast.datasets.dataset_evaluation import score
from autopodcast.datasets.dataset_http import DatasetError
from autopodcast.datasets.dataset_sync import read_lock, require_approved
from autopodcast.datasets.test_data import PROJECT, Entry, Lock, Manifest, Store, load_config
from autopodcast.media.audio import decode_pcm
from autopodcast.media.ingestion import ingest_file
from autopodcast.speech.transcript import Transcript, TranscriptSegment

pytestmark = pytest.mark.dataset


@pytest.fixture(scope="module")
def cached() -> tuple[Store, Lock, Manifest]:
    try:
        source = load_config(PROJECT).datasets["ascend"]
        lock = read_lock(PROJECT / "config/datasets.lock.json")
        store = Store(PROJECT, Path(".test-data"))
        with store.locked():
            manifest = store.verify(lock, source, include_rejected=False)
        if lock.counts() != lock.selection.counts:
            pytest.fail("Fixture selection is incomplete. See make test-data-verify.")
        return store, lock, manifest
    except (DatasetError, OSError, ValidationError) as exc:
        message = str(exc) if isinstance(exc, DatasetError) else type(exc).__name__
        pytest.fail(
            f"ASCEND fixtures unavailable or invalid. Run make test-data. {message}", pytrace=False
        )


def preprocess(path: Path, entry: Entry) -> bytes:
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "wav",
            "-i",
            str(path),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-f",
            "s16le",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    assert result.stdout
    assert abs(len(result.stdout) / (16000 * 2) - entry.audio.duration_seconds) <= 0.01
    return result.stdout


def check_cached_preprocessing(path: Path, entry: Entry) -> None:
    """Compare local paths without rendering fixture PCM or exception details in failures."""
    try:
        reference_pcm = preprocess(path, entry)
        matches = sys.platform != "linux" or decode_pcm(path) == reference_pcm
    except Exception:
        pytest.fail("Cached audio preprocessing failed", pytrace=False)
    if not matches:
        pytest.fail("Decoded PCM differs from the reference preprocessing", pytrace=False)


@pytest.mark.parametrize("failure", ["preprocess", "exception", "mismatch"])
def test_cached_preprocessing_failures_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def reference(path: Path, entry: Entry) -> bytes:
        if failure == "preprocess":
            raise OSError("private preprocessing detail")
        return b"private audio sentinel"

    def decode(path: Path) -> bytes:
        if failure == "exception":
            raise OSError("private decoder detail")
        return b"different audio sentinel"

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys.modules[__name__], "preprocess", reference)
    monkeypatch.setattr(sys.modules[__name__], "decode_pcm", decode)
    with pytest.raises(pytest.fail.Exception) as error:
        check_cached_preprocessing(tmp_path, cast(Entry, None))
    assert not error.value.pytrace
    assert "private" not in str(error.value)
    assert "sentinel" not in str(error.value)


def test_ingest_and_decode_cached_audio(cached: tuple[Store, Lock, Manifest]) -> None:
    store, lock, _ = cached
    seen = set()
    with store.locked(write=True):
        manifest = store.verify(
            lock, load_config(PROJECT).datasets["ascend"], include_rejected=False
        )
        work = store.path("temporary")
        work.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(prefix="decode-", dir=work) as temporary:
            for entry in manifest.samples.values():
                if entry.review_status == "rejected":
                    continue
                path = store.path(entry.audio_path)
                assert store.path(entry.transcript_path).read_text(encoding="utf-8").strip()
                ingested = ingest_file(path, Path(temporary), max_bytes=16 * 1024 * 1024)
                assert ingested.sha256 == entry.audio_sha256
                check_cached_preprocessing(ingested.path, entry)
                seen.add(entry.language)
    assert seen == set(lock.selection.counts), (
        "At least one non-rejected clip per language is needed"
    )


@pytest.mark.benchmark
def test_approved_local_transcription(cached: tuple[Store, Lock, Manifest]) -> None:
    store, lock, manifest = cached
    try:
        require_approved(manifest)
    except DatasetError as exc:
        raise pytest.fail.Exception(str(exc), pytrace=False) from None

    model_dir = os.environ.get("AUTOPODCAST_TEST_ASR_MODEL_DIR")
    if not model_dir or not Path(model_dir).is_dir():
        pytest.fail(
            "Set AUTOPODCAST_TEST_ASR_MODEL_DIR to a provisioned local Whisper model directory."
        )
    path = Path(model_dir).resolve()
    if not all((path / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json")):
        pytest.fail(
            "Provision model.bin, config.json and tokenizer.json in the local model directory."
        )

    np = import_module("numpy")
    faster_whisper = import_module("faster_whisper")
    model = faster_whisper.WhisperModel(
        str(path), device="cpu", compute_type="int8", local_files_only=True
    )
    if not model.model.is_multilingual:
        pytest.fail("Provision a multilingual Whisper checkpoint for mixed-language testing.")
    reports: list[dict[str, Any]] = []
    with store.locked(write=True):
        # Also recheck review state after loading the local model.
        source = load_config(PROJECT).datasets["ascend"]
        approved = require_approved(store.verify(lock, source, include_rejected=False))
        for name, entry in approved.items():
            pcm = preprocess(store.path(entry.audio_path), entry)
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            segments, info = model.transcribe(samples, task="transcribe", word_timestamps=True)
            output = [
                TranscriptSegment(
                    id=f"segment-{index}",
                    start_ms=round(segment.start * 1000),
                    end_ms=round(segment.end * 1000),
                    raw_text=segment.text,
                    words=[
                        {
                            "start_ms": round(word.start * 1000),
                            "end_ms": round(word.end * 1000),
                            "text": word.word,
                            "probability": word.probability,
                        }
                        for word in (segment.words or ())
                    ],
                )
                for index, segment in enumerate(segments)
            ]
            if not output or not any(segment.raw_text.strip() for segment in output):
                pytest.fail(f"ASR returned no speech for {name}", pytrace=False)
            assert all(
                segment.end_ms <= round(entry.audio.duration_seconds * 1000) + 20
                for segment in output
            )
            assert [segment.start_ms for segment in output] == sorted(
                segment.start_ms for segment in output
            )
            transcript = Transcript(
                schema_version="1.0",
                episode_id=name,
                transcript_id=f"{name}-local-asr",
                asr_model=path.name,
                segments=output,
            )
            serialized = transcript.model_dump_json()
            if Transcript.model_validate_json(serialized) != transcript:
                pytest.fail(f"Transcript JSON failed round-trip for {name}", pytrace=False)
            reference = store.path(entry.transcript_path).read_bytes().decode("utf-8")
            reports.append(
                {
                    "sample": name,
                    "audio_sha256": entry.audio_sha256,
                    "reference_sha256": entry.transcript_sha256,
                    "language": entry.language,
                    "model_language": info.language,
                    "metrics": score(reference, "".join(segment.raw_text for segment in output)),
                    "raw_transcript": json.loads(serialized),
                }
            )
        report = {
            "dataset_revision": lock.revision,
            "created_at": datetime.now(UTC).isoformat(),
            "samples": reports,
        }
        store.write_benchmark(report)
