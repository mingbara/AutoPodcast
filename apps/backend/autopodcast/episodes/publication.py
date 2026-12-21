"""Read-only inspection of candidate publication files in a v1 workspace."""

import hashlib
from enum import StrEnum
from pathlib import Path

from autopodcast.episodes.episode import (
    EpisodeError,
    _finished_transcript_bytes,
    _path,
    _read_identity,
    _workspace_lock,
)
from autopodcast.episodes.episode_labels import load_episode_labels
from autopodcast.media.ingestion import open_stored_audio
from autopodcast.summaries.summary_tasks import _load_task, _selected_summary_file


class PublicationScope(StrEnum):
    TRANSCRIPT = "transcript"
    SUMMARY = "summary"
    BOTH = "both"


def publication_preview(
    workspace: Path, scope: PublicationScope, revision: str | None = None
) -> dict[str, object]:
    return inspect_files(workspace, scope, revision)[0]


def inspect_files(
    workspace: Path, scope: PublicationScope, revision: str | None
) -> tuple[dict[str, object], str, dict[str, bytes]]:
    payloads: dict[str, bytes] = {}
    if scope == PublicationScope.TRANSCRIPT and revision is not None:
        raise EpisodeError("A summary revision requires summary or both scope")
    with _workspace_lock(_path(workspace), shared=True) as fd:
        path = Path(f"/proc/self/fd/{fd}")
        identity = _read_identity(path)
        labels = load_episode_labels(path, identity.task_id, f"sha256:{identity.audio_sha256}")
        with open_stored_audio(path, identity.audio_sha256, identity.audio_bytes):
            source, receipt, raw = _finished_transcript_bytes(path, identity)
        files: dict[str, dict[str, object]] = {}
        payloads["transcript"] = raw
        if scope != PublicationScope.SUMMARY:
            files["transcript"] = {
                "schema_version": "1.0",
                "sha256": receipt.sha256,
                "size_bytes": len(raw),
            }
        if scope != PublicationScope.TRANSCRIPT:
            task, manifest, transcript = _load_task(identity.task_id, source, path)
            if manifest.language != identity.language or manifest.transcript_hash != receipt.sha256:
                raise EpisodeError("Saved summary task does not match the episode")
            result, payload = _selected_summary_file(task, manifest, transcript, revision)
            payloads["summary"] = payload
            files["summary"] = {
                "schema_version": result.summary.schema_version,
                "revision": revision,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size_bytes": len(payload),
                "source_transcript_sha256": receipt.sha256,
                "may_include_verbatim_quotes": True,
                "includes_segment_ids": True,
            }
        return (
            {
                "version": 1,
                "local_task_id": identity.task_id,
                "labels": labels.model_dump(),
                "scope": scope,
                "files": files,
                "authorized": False,
            },
            identity.audio_sha256,
            payloads,
        )
