"""Selection, private fixture storage, integrity checks and human review."""

import fcntl
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import tomllib
import wave
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from autopodcast.datasets.dataset_http import DatasetError

# The editable package lives under apps/backend. Test data belongs to the checkout.
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PROJECT = (
    _PACKAGE_ROOT.parent.parent
    if _PACKAGE_ROOT.parts[-2:] == ("apps", "backend")
    else _PACKAGE_ROOT.parent
)
Language = Literal["mixed", "zh", "en"]
Split = Literal["test", "validation", "train"]
Review = Literal["pending_review", "approved", "rejected"]
Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9]{5,6}$")]
Shard = Annotated[
    str, StringConstraints(pattern=r"^main/(test|validation|train)-[0-9]{5}-of-[0-9]{5}\.parquet$")
]
_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U000323af]")
_METADATA_LIMIT = 16 * 1024 * 1024
_PAYLOAD_LIMIT = 64 * 1024 * 1024
_BENCHMARK_PATH = "outputs/benchmark.json"
_BENCHMARK_FORMAT = "autopodcast.asr-benchmark.v1"
_LATIN = re.compile(r"[A-Za-z]")
_SENSITIVE = re.compile(
    r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|https?://|(?:\d[\s().+-]*){7,}|"
    r"(?:身份证号码?|银行卡号|信用卡号|手机号码?|电话号码?|我的地址是|"
    r"\b(?:social security number|my (?:home address|phone number) is)\b)",
    re.IGNORECASE,
)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Selection(Model):
    split: Split
    min_duration: float = Field(gt=0)
    max_duration: float = Field(gt=0)
    counts: dict[Language, Annotated[int, Field(gt=0)]]

    @model_validator(mode="after")
    def check_criteria(self) -> "Selection":
        if self.min_duration > self.max_duration or not self.counts:
            raise ValueError("expected an ordered duration range and at least one language count")
        return self


class DownloadSettings(Model):
    max_download_mb: int = Field(gt=0)
    max_storage_mb: int = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0, le=6)


class Source(Model):
    repository: Literal["CAiRE/ASCEND", "BAAI/CS-Dialogue"]
    license: Literal["CC-BY-SA-4.0", "CC-BY-NC-SA-4.0"]
    license_url: str
    attribution: str
    provenance: str
    selection: Selection | None = None

    @property
    def url(self) -> str:
        return f"https://huggingface.co/datasets/{self.repository}"


class Config(Model):
    download: DownloadSettings
    datasets: dict[Literal["ascend", "cs-dialogue"], Source]

    @model_validator(mode="after")
    def check_sources(self) -> "Config":
        ascend = self.datasets.get("ascend")
        if (
            ascend is None
            or ascend.selection is None
            or ascend.repository != "CAiRE/ASCEND"
            or ascend.license != "CC-BY-SA-4.0"
        ):
            raise ValueError("expected the official ASCEND source, license and default selection")
        return self


class Location(Model):
    source_id: Identifier
    language: Language
    shard: Shard
    group: int = Field(ge=0)
    row: int = Field(ge=0)


class LockedSample(Location):
    audio_sha256: Digest
    transcript_sha256: Digest


class Lock(Model):
    schema_version: Literal[1] = 1
    repository: Literal["CAiRE/ASCEND"]
    revision: Revision
    license: Literal["CC-BY-SA-4.0"]
    selection: Selection
    samples: list[LockedSample] = Field(min_length=1)

    @model_validator(mode="after")
    def check_samples(self) -> "Lock":
        counts = self.counts()
        if (
            len({item.source_id for item in self.samples}) != len(self.samples)
            or len({(item.shard, item.group, item.row) for item in self.samples})
            != len(self.samples)
            or len({item.audio_sha256 for item in self.samples}) != len(self.samples)
            or any(
                not item.shard.startswith(f"main/{self.selection.split}-") for item in self.samples
            )
            or any(item.language not in counts for item in self.samples)
            or any(count > self.selection.counts[key] for key, count in counts.items())
        ):
            raise ValueError("duplicate or unexpected locked samples")
        return self

    def counts(self) -> dict[Language, int]:
        return {
            language: sum(item.language == language for item in self.samples)
            for language in self.selection.counts
        }

    def named(self) -> Iterator[tuple[str, LockedSample]]:
        counters: dict[Language, int] = {}
        for item in self.samples:
            counters[item.language] = counters.get(item.language, 0) + 1
            yield f"{item.language}_{counters[item.language]:03d}", item


class Audio(Model):
    duration_seconds: float = Field(gt=0)
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    format: Literal["wav"] = "wav"


class Entry(Model):
    source_id: Identifier
    language: Language
    audio_path: str
    transcript_path: str
    audio_sha256: Digest
    transcript_sha256: Digest
    audio: Audio
    downloaded_at: datetime
    reference_provenance: str
    speaker_id: int = Field(ge=0)
    start_seconds: Literal[0] = 0
    review_status: Review = "pending_review"
    reviewed_at: datetime | None = None

    @model_validator(mode="after")
    def check_review(self) -> "Entry":
        if (self.review_status == "pending_review") != (self.reviewed_at is None):
            raise ValueError("review state and timestamp disagree")
        return self


class Manifest(Model):
    schema_version: Literal[1] = 1
    dataset: Literal["ascend"] = "ascend"
    source_url: str
    revision: Revision
    split: Split
    license: Literal["CC-BY-SA-4.0"]
    attribution: str
    samples: dict[str, Entry]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scripts_in(text: str) -> tuple[bool, bool]:
    return bool(_HAN.search(text)), bool(_LATIN.search(text))


def matching_reference(text: str, language: Language) -> bool:
    return (
        scripts_in(text)
        == {"mixed": (True, True), "zh": (True, False), "en": (False, True)}[language]
    )


def sensitive_reference(text: str) -> bool:
    return bool(_SENSITIVE.search(text))


def inspect_audio(payload: bytes, selection: Selection) -> Audio:
    try:
        with wave.open(io.BytesIO(payload)) as stream:
            rate, channels, frames = (
                stream.getframerate(),
                stream.getnchannels(),
                stream.getnframes(),
            )
            duration = frames / rate
            if (
                not selection.min_duration <= duration <= selection.max_duration
                or len(stream.readframes(frames)) != frames * channels * stream.getsampwidth()
            ):
                raise DatasetError("WAV duration outside selection or truncated PCM data")
            return Audio(duration_seconds=duration, sample_rate=rate, channels=channels)
    except (wave.Error, EOFError, ZeroDivisionError) as exc:
        raise DatasetError("Expected a readable PCM WAV") from exc


def sample_paths(name: str) -> tuple[str, str]:
    if not re.fullmatch(r"(?:en|mixed|zh)_[0-9]{3,6}", name):
        raise DatasetError("Invalid dataset sample name")
    return f"audio/{name}.wav", f"transcripts/{name}.txt"


def json_bytes(value: BaseModel) -> bytes:
    return (value.model_dump_json(indent=2) + "\n").encode()


def profile_id(revision: str, selection: Selection) -> str:
    normalized = json.dumps([revision, selection.model_dump()], sort_keys=True)
    return sha256(normalized.encode())[:24]


def load_config(project: Path) -> Config:
    with (project / "config/datasets.toml").open("rb") as config:
        return Config.model_validate(tomllib.load(config))


def atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb", dir=path.parent, prefix=".autopodcast-", delete=False
    ) as temporary:
        temp = Path(temporary.name)
        try:
            temporary.write(payload)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


class Store:
    """Private directory controlled by the current user and serialized with flock."""

    def __init__(self, project: Path, output: Path, profile: str | None = None) -> None:
        self.root = project.resolve() / ".test-data"
        directory = output if output.is_absolute() else project.resolve() / output
        if not directory.is_relative_to(self.root) or ".." in directory.parts:
            raise DatasetError("--output-dir must be within the project's .test-data/")
        self._relative = directory.relative_to(self.root)
        if profile is not None:
            if not re.fullmatch(r"[0-9a-f]{24}", profile):
                raise DatasetError("Invalid dataset storage profile")
            self._relative = self._relative / "profiles" / profile
        self.directory = self.root / self._relative / "ascend"

    def checked(self, path: Path) -> Path:
        if not path.is_relative_to(self.root) or ".." in path.parts:
            raise DatasetError("Path leaves the local dataset directory")
        current = self.root
        for component in ("", *path.relative_to(self.root).parts):
            current /= component
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                break
            if not (
                stat.S_ISDIR(mode)
                if current != path
                else (stat.S_ISDIR(mode) or stat.S_ISREG(mode))
            ):
                raise DatasetError("Unsafe dataset path; expected a real directory or regular file")
        return path

    def path(self, relative: str) -> Path:
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts:
            raise DatasetError("Expected a relative path within the dataset bundle")
        return self.checked(self.directory / path)

    @contextmanager
    def locked(self, *, write: bool = False) -> Iterator[None]:
        self.checked(self.root)
        if write:
            self.root.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            if write:
                raise
            yield
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)

    def owned(self, *, create: bool = False) -> bool:
        marker = self.path(".managed")
        if marker.is_file():
            if marker.stat().st_size != 0 and (
                marker.stat().st_size != len(b"autopodcast-test-data-v1\n")
                or marker.read_bytes() != b"autopodcast-test-data-v1\n"
            ):
                raise DatasetError("Unrecognized dataset ownership marker")
            return True
        if create:
            directory = self.path(".")
            if directory.exists() and any(directory.iterdir()):
                raise DatasetError("Choose an empty output directory; existing files are unmanaged")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            marker.touch(mode=0o600, exist_ok=False)
            return True
        return False

    def _metadata(self, relative: str) -> bytes | None:
        path = self.path(relative)
        if not path.is_file():
            return None
        if path.stat().st_size > _METADATA_LIMIT:
            raise DatasetError(f"Local metadata exceeds the size limit at {relative}")
        with path.open("rb") as stream:
            payload = stream.read(_METADATA_LIMIT + 1)
        if len(payload) > _METADATA_LIMIT:
            raise DatasetError(f"Local metadata exceeds the size limit at {relative}")
        return payload

    def local_lock(self) -> Lock | None:
        data = self._metadata("selection.json")
        return Lock.model_validate_json(data) if data is not None else None

    def manifest(self) -> Manifest | None:
        data = self._metadata("manifest.json")
        return Manifest.model_validate_json(data) if data is not None else None

    def write(self, relative: str, payload: bytes) -> None:
        path = self.path(relative)
        if path.is_file() and path.stat().st_size == len(payload):
            with path.open("rb") as stream:
                if stream.read(len(payload) + 1) == payload:
                    return
        atomic_write(path, payload)

    def matching_bytes(self, relative: str, digest: str) -> bytes | None:
        path = self.path(relative)
        try:
            with path.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size > _PAYLOAD_LIMIT:
                    return None
                data = stream.read(_PAYLOAD_LIMIT + 1)
        except FileNotFoundError:
            return None
        return data if len(data) <= _PAYLOAD_LIMIT and sha256(data) == digest else None

    def cached(self, name: str, locked: LockedSample) -> tuple[bytes, bytes] | None:
        audio_path, text_path = sample_paths(name)
        audio = self.matching_bytes(audio_path, locked.audio_sha256)
        text = self.matching_bytes(text_path, locked.transcript_sha256)
        return (audio, text) if audio is not None and text is not None else None

    def payload_size(self, manifest: Manifest) -> int:
        return sum(
            self.path(relative).stat().st_size
            for name in manifest.samples
            for relative in sample_paths(name)
        )

    def verify(self, lock: Lock, source: Source, *, include_rejected: bool = True) -> Manifest:
        def fail(detail: str) -> DatasetError:
            return DatasetError(f"{detail}; run make test-data to repair or populate the cache")

        if not self.owned() or (manifest := self.manifest()) is None:
            raise fail("Local dataset manifest missing")
        if (
            self.local_lock() != lock
            or manifest.revision != lock.revision
            or manifest.split != lock.selection.split
            or manifest.license != lock.license
            or manifest.source_url != source.url
            or manifest.attribution != source.attribution
            or set(manifest.samples) != {name for name, _ in lock.named()}
            or not self._metadata("LICENSE.txt")
            or not self._metadata("ATTRIBUTION.md")
        ):
            raise fail("Local dataset does not match the pinned selection or license")
        for name, item in lock.named():
            fields = manifest.samples[name]
            if (
                (fields.audio_path, fields.transcript_path) != sample_paths(name)
                or fields.source_id != item.source_id
                or fields.language != item.language
                or fields.audio_sha256 != item.audio_sha256
                or fields.transcript_sha256 != item.transcript_sha256
                or fields.reference_provenance != source.provenance
            ):
                raise fail(f"Missing, corrupt or mismatched sample {name}")
            if fields.review_status == "rejected" and not include_rejected:
                continue
            payload = self.cached(name, item)
            if payload is None:
                raise fail(f"Missing, corrupt or mismatched sample {name}")
            audio, raw_text = payload
            text = raw_text.decode("utf-8")
            if (
                not matching_reference(text, item.language)
                or sensitive_reference(text)
                or inspect_audio(audio, lock.selection) != fields.audio
            ):
                raise fail(f"Audio or transcript validation failed for {name}")
        return manifest

    def review(self, lock: Lock, source: Source, name: str, decision: Review) -> Entry:
        manifest = self.verify(lock, source)
        if name not in manifest.samples:
            raise DatasetError("Unknown sample; use --status to list sample names")
        entry = manifest.samples[name]
        if entry.review_status != decision:
            entry.review_status = decision
            entry.reviewed_at = datetime.now(UTC) if decision != "pending_review" else None
            self.write("manifest.json", json_bytes(manifest))
        return entry

    def _owns_benchmark(self) -> bool:
        try:
            raw = self._metadata(_BENCHMARK_PATH)
            data = json.loads(raw) if raw is not None else None
        except (ValueError, DatasetError):
            return False
        return isinstance(data, dict) and data.get("format") == _BENCHMARK_FORMAT

    def write_benchmark(self, report: Mapping[str, object]) -> None:
        if self.path(_BENCHMARK_PATH).exists() and not self._owns_benchmark():
            raise DatasetError("Move the unmanaged file at outputs/benchmark.json first")
        payload = json.dumps({**report, "format": _BENCHMARK_FORMAT}, ensure_ascii=False, indent=2)
        self.write(_BENCHMARK_PATH, (payload + "\n").encode())

    def remove_sample(self, name: str, item: LockedSample) -> None:
        for relative, digest in zip(
            sample_paths(name), (item.audio_sha256, item.transcript_sha256), strict=True
        ):
            path = self.path(relative)
            if path.exists():
                if not path.is_file() or self.matching_bytes(relative, digest) is None:
                    print(f"Leaving unverified file {path}")
                    continue
                print(f"Removing {path}")
                path.unlink()

    def clean(self) -> None:
        if not self.owned():
            print("No managed ASCEND dataset at the selected location.")
            return
        lock = self.local_lock()
        if lock:
            for name, item in lock.named():
                self.remove_sample(name, item)
        files = ["manifest.json", "selection.json", "LICENSE.txt", "ATTRIBUTION.md"]
        if self._owns_benchmark():
            files.append(_BENCHMARK_PATH)
        for relative in [*files, ".managed"]:
            path = self.path(relative)
            if path.is_file():
                print(f"Removing {path}")
                path.unlink()
        for directory in ("audio", "transcripts", "temporary", "outputs", "."):
            path = self.path(directory)
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
