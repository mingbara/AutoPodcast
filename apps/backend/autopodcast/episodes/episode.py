"""Resumable local audio-to-summary handoff in one trusted private workspace."""

import fcntl
import hashlib
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field, ValidationError

from autopodcast.episodes.episode_labels import (
    FILENAME,
    EpisodeLabels,
    WorkspaceDisplay,
    load_episode_labels,
)
from autopodcast.exports.export_history import export_status
from autopodcast.exports.obsidian import export_note
from autopodcast.media.ingestion import ingest_file, load_stored_audio
from autopodcast.speech.asr import ASRBackend
from autopodcast.speech.checkpoint import check_absent_checkpoint, checkpoint_status
from autopodcast.speech.subtitle_files import SubtitleFileError, write_subtitles
from autopodcast.speech.transcript import Transcript
from autopodcast.speech.transcription import transcribe_stored_audio
from autopodcast.storage.artifacts import publish_new_file, rename_new_directory, replace_local_file
from autopodcast.storage.json_input import (
    TRANSCRIPT_JSON_LIMIT,
    JSONInputError,
    parse_json,
    read_bounded,
)
from autopodcast.summaries.map_reduce import (
    ResumePlan,
    map_prepare,
    reduce_prepare,
    require_plan_field,
    resume_plan,
)
from autopodcast.summaries.summary import Contract, Hash, Language, SummaryError, TaskID
from autopodcast.summaries.summary_tasks import _load_task, _prepare_task

MAX_AUDIO_BYTES = 1024 * 1024 * 1024
type Model = Literal["x-asr", "whisper-small"]
type BackendFactory = Callable[[Model], ASRBackend]


class EpisodeError(ValueError):
    """Local episode failure without private payloads."""


class _WorkspaceBusy(EpisodeError):
    pass


class EpisodeIdentity(Contract):
    version: Literal[1]
    task_id: TaskID
    audio_sha256: Hash
    audio_bytes: int = Field(gt=0, le=MAX_AUDIO_BYTES)
    model: Model
    language: Language


class TranscriptReceipt(Contract):
    version: Literal[1]
    sha256: Hash
    duration_checked: bool


def _path(workspace: Path) -> Path:
    path = workspace.absolute()
    if ".." in path.parts:
        raise EpisodeError("Episode workspace must not use traversal")
    # Walk top-down so another local user cannot replace a checked descendant.
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            raise EpisodeError("Episode workspace parent directory must already exist") from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid()):
            raise EpisodeError("Episode workspace requires trusted, non-symlink ancestors")
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise EpisodeError("Episode workspace cannot use a shared writable ancestor")
    return path


@contextmanager
def _workspace_lock(path: Path, *, shared: bool = False) -> Iterator[int]:
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise EpisodeError("Episode workspace must be private and owned by the current user")
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise _WorkspaceBusy("Episode workspace is already in use") from None
        yield fd
    finally:
        os.close(fd)


def create_workspace(
    source: Path,
    workspace: Path,
    model: Model,
    language: str,
    *,
    title: str | None = None,
    show: str | None = None,
) -> Path:
    try:
        labels = EpisodeLabels(title=title, show=show)
    except ValidationError:
        raise EpisodeError(
            "Episode title and show must be visible single lines of 1–120 characters"
        ) from None
    path = _path(workspace)
    if os.path.lexists(path):
        raise EpisodeError("Episode workspace already exists; use episode resume")
    with tempfile.TemporaryDirectory(prefix=".episode-", dir=path.parent) as temporary:
        staging = Path(temporary) / "workspace"
        _stage_workspace(source, staging, model, language, labels)
        rename_new_directory(staging, path)
    return path


def _stage_workspace(
    source: Path, staging: Path, model: Model, language: str, labels: EpisodeLabels
) -> None:
    """Build an unpublished workspace inside the caller's private staging directory."""
    staging.mkdir(mode=0o700)
    audio = ingest_file(source, staging, max_bytes=MAX_AUDIO_BYTES)
    try:
        identity = EpisodeIdentity(
            version=1,
            task_id=f"task_{uuid4().hex}",
            audio_sha256=audio.sha256,
            audio_bytes=audio.size_bytes,
            model=model,
            language=language,
        )
    except ValidationError:
        raise EpisodeError("Unsupported episode model or summary language") from None
    publish_new_file(staging / "episode.json", identity.model_dump_json().encode())
    if labels.title is not None or labels.show is not None:
        display = WorkspaceDisplay(
            version=1,
            task_id=identity.task_id,
            audio_sha256=audio.sha256,
            labels=labels,
        )
        publish_new_file(staging / FILENAME, display.model_dump_json().encode())


def _transcript(
    path: Path,
    identity: EpisodeIdentity,
    backend_factory: BackendFactory,
    *,
    check_stop: Callable[[], None] | None = None,
) -> tuple[Path, TranscriptReceipt]:
    stage = path / "transcription"
    if not os.path.lexists(stage):
        audio = load_stored_audio(path, identity.audio_sha256, identity.audio_bytes)
        backend = backend_factory(identity.model)
        # Keep the checkpoint outside staging so it survives a failed publication.
        with tempfile.TemporaryDirectory(prefix=".transcription-", dir=path) as temporary:
            staging = Path(temporary) / "stage"
            staging.mkdir(mode=0o700)
            draft = staging / "transcript.json"
            result = transcribe_stored_audio(
                audio,
                draft,
                backend,
                checkpoint_path=path / "checkpoint.json",
                check_stop=check_stop,
            )
            data = read_bounded(draft, TRANSCRIPT_JSON_LIMIT)
            receipt = TranscriptReceipt(
                version=1,
                sha256=hashlib.sha256(data).hexdigest(),
                duration_checked=result.duration_checked,
            )
            publish_new_file(staging / "receipt.json", receipt.model_dump_json().encode())
            rename_new_directory(staging, stage)
    return _read_finished_transcript(path, identity)


def _read_finished_transcript(
    path: Path, identity: EpisodeIdentity
) -> tuple[Path, TranscriptReceipt]:
    source, receipt, _ = _finished_transcript_bytes(path, identity)
    return source, receipt


def _finished_transcript_bytes(
    path: Path, identity: EpisodeIdentity
) -> tuple[Path, TranscriptReceipt, bytes]:
    stage = path / "transcription"
    if not os.path.lexists(stage):
        raise EpisodeError("Transcription is unfinished; run episode resume first")
    if stage.is_symlink() or not stage.is_dir():
        raise EpisodeError("Episode transcription stage must be a real directory")
    source = stage / "transcript.json"
    raw = read_bounded(source, TRANSCRIPT_JSON_LIMIT)
    receipt = parse_json(TranscriptReceipt, read_bounded(stage / "receipt.json", 2048))
    if hashlib.sha256(raw).hexdigest() != receipt.sha256:
        raise EpisodeError("Saved episode transcript hash does not match")
    transcript = parse_json(Transcript, raw)
    if transcript.episode_id != f"sha256:{identity.audio_sha256}":
        raise EpisodeError("Saved transcript belongs to a different episode")
    return source, receipt, raw


def _read_identity(path: Path) -> EpisodeIdentity:
    return parse_json(EpisodeIdentity, read_bounded(path / "episode.json", 4096))


def _check_summary_task(path: Path, identity: EpisodeIdentity, transcript: Path) -> None:
    _, manifest, _ = _load_task(identity.task_id, transcript, path)
    if manifest.language != identity.language:
        raise EpisodeError("Saved summary language does not match the episode")


@contextmanager
def episode_summary_target(workspace: Path) -> Iterator[tuple[str, Path, Path]]:
    """Resolve an existing episode task; hold the workspace lock until the caller exits."""
    path = _path(workspace)
    with _workspace_lock(path):
        identity = _read_identity(path)
        transcript, _ = _read_finished_transcript(path, identity)
        try:
            _check_summary_task(path, identity, transcript)
        except FileNotFoundError:
            raise EpisodeError("Summary task is missing; run episode resume first") from None
        yield identity.task_id, transcript, path


def _recovery_commands(workspace: Path, plan: ResumePlan) -> dict[str, object]:
    """Describe a local repair handoff without opening a response or writing a draft."""
    response = Path(require_plan_field(plan, "path"))
    draft = str(response.with_name(f"recovery-{response.name}"))
    prefix = ["podcast-ai", "summary"]
    result: dict[str, object] = {"draft": draft}
    if plan["next"] == "review_direct":
        result["import_argv"] = [*prefix, "direct-import", str(workspace), draft, "--workspace"]
        result["notice"] = "Save a corrected private draft; keep the original reply unchanged."
        return result
    if plan["next"] == "review_map":
        target = [str(workspace), require_plan_field(plan, "chunk")]
        result["repair_argv"] = [
            *prefix,
            "map-repair",
            *target,
            str(response),
            "--workspace",
            "--output",
            draft,
        ]
        result["import_argv"] = [*prefix, "map-import", *target, draft, "--workspace"]
    else:
        result["repair_argv"] = [
            *prefix,
            "reduce-repair",
            str(workspace),
            str(response),
            "--workspace",
            "--output",
            draft,
        ]
        result["import_argv"] = [*prefix, "reduce-import", str(workspace), draft, "--workspace"]
    result["notice"] = (
        "Review the repaired draft before importing it. Use --drop-unmatched only to omit "
        "optional quotes without a unique match, or save a manually corrected private copy."
    )
    return result


def _entry_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def rename_episode(
    workspace: Path, *, title: str | None = None, show: str | None = None
) -> EpisodeLabels:
    if title is None and show is None:
        raise EpisodeError("Provide --title or --show; pass an empty string to clear a label")
    path = _path(workspace)
    with _workspace_lock(path):
        identity = _read_identity(path)
        old = load_episode_labels(path, identity.task_id, f"sha256:{identity.audio_sha256}")
        try:
            labels = EpisodeLabels(
                title=old.title if title is None else title or None,
                show=old.show if show is None else show or None,
            )
        except ValidationError:
            raise EpisodeError(
                "Episode title and show must be visible single lines of 1–120 characters"
            ) from None
        display = WorkspaceDisplay(
            version=1,
            task_id=identity.task_id,
            audio_sha256=identity.audio_sha256,
            labels=labels,
        )
        replace_local_file(path / FILENAME, display.model_dump_json().encode())
        return labels


def list_episodes(root: Path) -> list[dict[str, object]]:
    """Read immediate workspace children, inventory only; use status for integrity checks."""
    root = _path(root)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in (0, os.geteuid())
        or info.st_mode & 0o022
    ):
        raise EpisodeError("Episode list root must be a trusted, non-symlink directory")
    rows: list[dict[str, object]] = []
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if index >= 4096:
                raise EpisodeError("Episode list root has more than 4096 entries")
            path = Path(entry.path)
            if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                continue
            if not _entry_exists(path / "episode.json"):
                continue
            row: dict[str, object] = {"workspace": str(path)}
            try:
                with _workspace_lock(path, shared=True):
                    identity = _read_identity(path)
                    labels = load_episode_labels(
                        path, identity.task_id, f"sha256:{identity.audio_sha256}"
                    )
                    task = path / "summary-tasks" / identity.task_id
                    state = "transcription_pending"
                    if _entry_exists(path / "transcription"):
                        state = "summary_preparation_pending"
                        if _entry_exists(task):
                            state = (
                                "summary_saved"
                                if _entry_exists(task / "validated.json")
                                else "summary_pending"
                            )
                    row.update(
                        state=state,
                        task_id=identity.task_id,
                        **labels.model_dump(exclude_none=True),
                    )
            except _WorkspaceBusy:
                row["state"] = "busy"
            except (EpisodeError, OSError, JSONInputError, SummaryError):
                row["state"] = "unavailable"
            rows.append(row)
    return sorted(rows, key=lambda row: str(row["workspace"]))


def episode_status(workspace: Path) -> dict[str, object]:
    """Inspect a stopped workspace without reading audio, running stages or writing files."""
    path = _path(workspace)
    with _workspace_lock(path, shared=True):
        identity = _read_identity(path)
        report: dict[str, object] = {
            "workspace": str(path),
            "audio_sha256": identity.audio_sha256,
            "model": identity.model,
            "language": identity.language,
            "task_id": identity.task_id,
        }
        labels = load_episode_labels(path, identity.task_id, f"sha256:{identity.audio_sha256}")
        report.update(labels.model_dump(exclude_none=True))
        if not _entry_exists(path / "transcription"):
            checkpoint = path / "checkpoint.json"
            report["state"] = "transcription_pending"
            if _entry_exists(checkpoint):
                report["checkpoint"] = checkpoint_status(
                    checkpoint, expected_audio_sha256=identity.audio_sha256
                )
            else:
                check_absent_checkpoint(checkpoint)
                report["checkpoint"] = None
            return report

        transcript, receipt = _read_finished_transcript(path, identity)
        report.update(
            transcript=str(transcript),
            duration_check="checked" if receipt.duration_checked else "unavailable",
        )
        root = path / "summary-tasks"
        if _entry_exists(root) and (root.is_symlink() or not root.is_dir()):
            raise EpisodeError("Summary task store must be a real directory")
        if not _entry_exists(root / identity.task_id):
            report["state"] = "summary_preparation_pending"
            return report

        _check_summary_task(path, identity, transcript)
        plan = resume_plan(identity.task_id, transcript, path)
        summary: dict[str, object] = dict(plan)
        if plan["next"] in ("review_map", "review_reduce", "review_direct"):
            summary["recovery"] = _recovery_commands(path, plan)
        report.update(
            state="summary",
            summary=summary,
            export=export_status(root / identity.task_id, identity.task_id),
        )
        return report


def advance_episode(
    workspace: Path,
    backend_factory: BackendFactory,
    *,
    prepare_next: bool = False,
    export_dir: Path | None = None,
) -> dict[str, object]:
    """Finish local stages, then find the same task's next offline summary step."""
    path = _path(workspace)
    with _workspace_lock(path):
        return _advance_locked(
            path,
            _read_identity(path),
            backend_factory,
            prepare_next=prepare_next,
            export_dir=export_dir,
        )


def _advance_locked(
    path: Path,
    identity: EpisodeIdentity,
    backend_factory: BackendFactory,
    *,
    prepare_next: bool = False,
    export_dir: Path | None = None,
    check_stop: Callable[[], None] | None = None,
) -> dict[str, object]:
    transcript, receipt = _transcript(path, identity, backend_factory, check_stop=check_stop)
    subtitles: dict[str, str] = {}
    subtitle_errors: dict[str, str] = {}
    for format_name in ("srt", "vtt"):
        output = path / f"transcript.{format_name}"
        try:
            write_subtitles(transcript, output, reuse=True)
        except (SubtitleFileError, OSError, JSONInputError):
            subtitle_errors[format_name] = "Cannot render, verify or publish this subtitle"
        else:
            subtitles[format_name] = str(output)
    task = _prepare_task(transcript, path, identity.language, identity.task_id, reuse=True)
    plan = resume_plan(task.task_id, transcript, path)
    next_step = plan["next"]
    summary: dict[str, object] = dict(plan)
    if prepare_next and next_step == "map":
        summary["package"] = str(
            map_prepare(task.task_id, transcript, path, require_plan_field(plan, "chunk"))
        )
    elif prepare_next and next_step == "reduce":
        summary["package"] = str(reduce_prepare(task.task_id, transcript, path))
    elif next_step in ("review_map", "review_reduce", "review_direct"):
        summary["recovery"] = _recovery_commands(path, plan)
    elif export_dir is not None and next_step == "export":
        note, reused = export_note(task.task_id, transcript, path, export_dir)
        summary.update(note=str(note), reused_note=reused)
    return {
        "workspace": str(path),
        "audio_sha256": identity.audio_sha256,
        "model": identity.model,
        "transcript": str(transcript),
        "duration_check": "checked" if receipt.duration_checked else "unavailable",
        "subtitles": subtitles,
        "subtitle_errors": subtitle_errors,
        "summary": summary,
    }
