"""Read the official pinned ASCEND Parquet split without running dataset scripts."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from pydantic import Field, ValidationError

from autopodcast.datasets.dataset_http import DatasetError, Download, RangeFile
from autopodcast.datasets.test_data import (
    Audio,
    Identifier,
    Language,
    Location,
    LockedSample,
    Model,
    Selection,
    Source,
    inspect_audio,
    matching_reference,
    sensitive_reference,
    sha256,
)

_META = ["id", "language", "duration", "transcription", "original_speaker_id"]


class Row(Model):
    id: Identifier
    language: Language
    duration: float = Field(gt=0)
    transcription: str = Field(min_length=1)
    original_speaker_id: int = Field(ge=0)

    def eligible(self, selection: Selection) -> bool:
        return (
            self.language in selection.counts
            and selection.min_duration <= self.duration <= selection.max_duration
            and matching_reference(self.transcription, self.language)
            and not sensitive_reference(self.transcription)
        )


@dataclass(frozen=True)
class Clip:
    locked: LockedSample
    audio: bytes
    transcript: bytes
    audio_info: Audio
    speaker_id: int

    @property
    def size(self) -> int:
        return len(self.audio) + len(self.transcript)


def _row(raw: Any) -> Row:
    try:
        row = Row.model_validate(raw)
    except ValidationError:
        raise DatasetError("ASCEND metadata has an invalid schema or missing transcript") from None
    if not row.transcription.strip():
        raise DatasetError("ASCEND metadata contains a blank reference transcript")
    return row


def _audio(raw: Any) -> bytes:
    if not isinstance(raw, dict) or not isinstance((audio := raw.get("bytes")), bytes) or not audio:
        raise DatasetError("ASCEND audio field has no embedded WAV bytes")
    return audio


def _clip(location: Location, row: Row, audio: bytes, selection: Selection) -> Clip:
    info = inspect_audio(audio, selection)
    if abs(info.duration_seconds - row.duration) > 0.02:
        raise DatasetError(f"ASCEND audio duration disagrees with its reference for row {row.id}")
    transcript = row.transcription.encode()
    return Clip(
        locked=LockedSample(
            source_id=location.source_id,
            language=location.language,
            shard=location.shard,
            group=location.group,
            row=location.row,
            audio_sha256=sha256(audio),
            transcript_sha256=sha256(transcript),
        ),
        audio=audio,
        transcript=transcript,
        audio_info=info,
        speaker_id=row.original_speaker_id,
    )


class Ascend:
    def __init__(self, source: Source, revision: str, selection: Selection, http: Download) -> None:
        self.source = source
        self.revision = revision
        self.selection = selection
        self.http = http
        self.shards: list[str] = []

    def verify_source(self) -> None:
        url = (
            f"https://huggingface.co/api/datasets/{self.source.repository}/revision/{self.revision}"
        )
        payload, _ = self.http.get(url, maximum=1024 * 1024)
        try:
            data = json.loads(payload)
            licenses = data["cardData"]["license"]
            license_ok = (
                self.source.license.lower() in licenses
                if isinstance(licenses, list)
                else self.source.license.lower() == licenses
            )
            if (
                data["sha"] != self.revision
                or data["private"] is not False
                or data["gated"] is not False
                or not license_ok
                or data["cardData"]["annotations_creators"] != ["expert-generated"]
            ):
                raise DatasetError(
                    "Pinned ASCEND revision, public access, annotations or license differs"
                )
            allowed = re.compile(rf"main/{self.selection.split}-\d{{5}}-of-\d{{5}}\.parquet")
            self.shards = sorted(
                item["rfilename"]
                for item in data["siblings"]
                if allowed.fullmatch(item["rfilename"])
            )
        except (TypeError, KeyError, ValueError):
            raise DatasetError(
                "Invalid response from the pinned ASCEND metadata endpoint"
            ) from None
        if not self.shards or len(set(self.shards)) != len(self.shards):
            raise DatasetError("ASCEND split has no unique selective Parquet shards")

    @contextmanager
    def _parquet(self, shard: str) -> Iterator[Any]:
        if shard not in self.shards:
            raise DatasetError("Locked shard is absent from the pinned split")
        try:
            parquet = import_module("pyarrow.parquet")
        except ImportError:
            raise DatasetError(
                "Install the optional reader with uv sync --locked --extra test-data"
            ) from None

        print(f"Reading selected ranges of {shard} ({self.http.transferred:,} bytes received)")
        url = f"{self.source.url}/resolve/{self.revision}/{shard}"
        with RangeFile(self.http, url) as remote:
            try:
                reader = parquet.ParquetFile(
                    remote,
                    pre_buffer=False,
                    thrift_string_size_limit=1_048_576,
                    thrift_container_size_limit=100_000,
                )
                if not set([*_META, "audio"]).issubset(reader.schema_arrow.names):
                    raise DatasetError("ASCEND Parquet schema is missing expected fields")
                yield reader
            except (OSError, ValueError, IndexError, TypeError):
                raise DatasetError(
                    "Could not read the pinned ASCEND Parquet schema or data"
                ) from None

    def select(self, storage_limit: int) -> list[Clip]:
        """Use official shard/row order, stopping once every requested quota is met."""
        remaining = dict(self.selection.counts)
        selected: list[Clip] = []
        seen_ids: set[str] = set()
        seen_audio: set[str] = set()
        size = 0
        for shard in self.shards:
            with self._parquet(shard) as reader:
                for group in range(reader.num_row_groups):
                    metadata = reader.read_row_group(group, columns=_META, use_threads=False)
                    audio = None
                    for index, raw in enumerate(metadata.to_pylist()):
                        row = _row(raw)
                        if row.id in seen_ids:
                            raise DatasetError(f"Duplicate ASCEND source ID {row.id}")
                        seen_ids.add(row.id)
                        if not remaining.get(row.language) or not row.eligible(self.selection):
                            continue
                        if audio is None:
                            audio = reader.read_row_group(
                                group, columns=["audio.bytes"], use_threads=False
                            ).column("audio")
                        location = Location(
                            source_id=row.id,
                            language=row.language,
                            shard=shard,
                            group=group,
                            row=index,
                        )
                        clip = _clip(location, row, _audio(audio[index].as_py()), self.selection)
                        if clip.locked.audio_sha256 in seen_audio:
                            continue
                        seen_audio.add(clip.locked.audio_sha256)
                        size += clip.size
                        if size > storage_limit:
                            raise DatasetError("Extracted sample storage budget exceeded")
                        remaining[row.language] -= 1
                        selected.append(clip)
                        if not any(remaining.values()):
                            return selected
        return selected

    def restore(self, missing: list[tuple[LockedSample, bytes | None]]) -> Iterator[Clip]:
        """Read only the locked row groups, and skip audio columns for text-only repairs."""
        shards: dict[str, dict[int, list[tuple[LockedSample, bytes | None]]]] = {}
        for item, cached_audio in missing:
            shards.setdefault(item.shard, {}).setdefault(item.group, []).append(
                (item, cached_audio)
            )
        for shard, groups in shards.items():
            with self._parquet(shard) as reader:
                for group, selected in groups.items():
                    columns = list(_META)
                    if any(audio is None for _, audio in selected):
                        columns.append("audio.bytes")
                    table = reader.read_row_group(group, columns=columns, use_threads=False)
                    for item, audio in selected:
                        row = _row(table.select(_META).slice(item.row, 1).to_pylist()[0])
                        if (
                            row.id != item.source_id
                            or row.language != item.language
                            or not row.eligible(self.selection)
                        ):
                            raise DatasetError(
                                f"ASCEND locked metadata changed for row {item.source_id}"
                            )
                        if audio is None:
                            audio = _audio(table.column("audio")[item.row].as_py())
                        clip = _clip(item, row, audio, self.selection)
                        if clip.locked != item:
                            raise DatasetError(
                                f"ASCEND locked checksums changed for row {item.source_id}"
                            )
                        yield clip
