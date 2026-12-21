"""Versioned, read-only projection for the localhost episode preview."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Literal

from autopodcast.episodes.episode import (
    EpisodeError,
    EpisodeIdentity,
    _path,
    _read_finished_transcript,
    _read_identity,
    _workspace_lock,
)
from autopodcast.episodes.episode_labels import load_episode_labels
from autopodcast.media.ingestion import open_stored_audio
from autopodcast.summaries.summary import Contract, Hash, Summary
from autopodcast.summaries.summary_tasks import _load_task, _read_validated


class PreviewAudio(Contract):
    sha256: Hash
    size_bytes: int


class PreviewSegment(Contract):
    id: str
    start_ms: int
    end_ms: int
    raw_text: str


class PreviewLabels(Contract):
    title: str | None
    show: str | None


class PreviewEntry(Contract):
    text: str
    segment_ids: list[str]
    speaker: str | None = None
    verification_status: Literal["speaker_claim", "unverified", "inference"] | None = None
    ai_context: str | None = None
    translation: str | None = None


class PreviewSection(Contract):
    id: str
    entries: list[PreviewEntry]


class EpisodePreview(Contract):
    version: Literal[1]
    episode_id: str
    audio: PreviewAudio
    labels: PreviewLabels
    segments: list[PreviewSegment]
    sections: list[PreviewSection]


def _sections(summary: Summary) -> list[PreviewSection]:
    groups: dict[str, list[PreviewEntry]] = {
        key: [PreviewEntry(text=row.text, segment_ids=row.segment_ids) for row in rows]
        for key, rows in (
            ("tldr", summary.tldr),
            ("executive_summary", summary.executive_summary),
            ("detailed_summary", summary.detailed_summary),
            ("key_points", summary.key_points),
            ("references", summary.references),
            ("critical_analysis", summary.critical_analysis),
            ("actionable_insights", summary.actionable_insights),
            ("open_questions", summary.open_questions),
        )
    }
    groups["chapters"] = [
        PreviewEntry(text=f"{row.title}\n{row.summary}", segment_ids=row.segment_ids)
        for row in summary.chapters
    ]
    groups["concepts"] = [
        PreviewEntry(
            text=f"{row.term}\n{row.source_explanation}",
            segment_ids=row.segment_ids,
            ai_context=row.ai_context,
        )
        for row in summary.concepts
    ]
    groups["claims"] = [
        PreviewEntry(
            text=row.claim,
            segment_ids=row.evidence_segment_ids,
            speaker=row.speaker,
            verification_status=row.verification_status,
        )
        for row in summary.claims
    ]
    groups["quotes"] = [
        PreviewEntry(text=row.quote, segment_ids=row.segment_ids, translation=row.translation)
        for row in summary.quotes
    ]
    return [PreviewSection(id=key, entries=rows) for key, rows in groups.items() if rows]


@contextmanager
def open_episode_preview(
    workspace: Path, *, expected_directory: tuple[int, int] | None = None
) -> Iterator[tuple[EpisodePreview, BinaryIO]]:
    """Read a completed private workspace through its locked directory descriptor."""
    with _workspace_lock(_path(workspace), shared=True) as fd:
        if expected_directory is not None:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != expected_directory:
                raise EpisodeError("Selected workspace was replaced")
        # The Linux proc descriptor anchors all subsequent workspace-relative reads.
        path = Path(f"/proc/self/fd/{fd}")
        with _open_locked_preview(path, _read_identity(path)) as result:
            yield result


@contextmanager
def _open_locked_preview(
    path: Path, identity: EpisodeIdentity
) -> Iterator[tuple[EpisodePreview, BinaryIO]]:
    source, receipt = _read_finished_transcript(path, identity)
    try:
        task, manifest, transcript = _load_task(identity.task_id, source, path)
        if manifest.language != identity.language or manifest.transcript_hash != receipt.sha256:
            raise EpisodeError("Saved summary task does not match the episode")
        validated = _read_validated(task / "validated.json", manifest, transcript)
    except FileNotFoundError:
        raise EpisodeError("Preview needs a validated episode summary") from None
    labels = load_episode_labels(path, identity.task_id, transcript.episode_id)
    with open_stored_audio(path, identity.audio_sha256, identity.audio_bytes) as audio:
        yield (
            EpisodePreview(
                version=1,
                episode_id=transcript.episode_id,
                audio=PreviewAudio(sha256=identity.audio_sha256, size_bytes=identity.audio_bytes),
                labels=PreviewLabels(title=labels.title, show=labels.show),
                segments=[
                    PreviewSegment(
                        id=s.id, start_ms=s.start_ms, end_ms=s.end_ms, raw_text=s.raw_text
                    )
                    for s in transcript.segments
                ],
                sections=_sections(validated.summary),
            ),
            audio,
        )
