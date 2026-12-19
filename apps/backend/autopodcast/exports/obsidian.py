"""Export one offline episode note without merging into or replacing user files."""

import hashlib
import json
import logging
import os
import re
import stat
import string
import tempfile
from collections.abc import Iterable
from pathlib import Path

from autopodcast.episodes.episode_labels import EpisodeLabels, load_episode_labels
from autopodcast.exports.export_history import record_export
from autopodcast.speech.transcript import Transcript
from autopodcast.summaries.summary import Point, SummaryError, ValidatedSummary
from autopodcast.summaries.summary_tasks import load_export_source

_LOG = logging.getLogger(__name__)
_ENTITIES = str.maketrans({c: f"&#{ord(c)};" for c in string.punctuation})


def _literal(text: str) -> str:
    """One prose line: do not interpolate input as Markdown, HTML or wikilink syntax."""
    line = " ".join(text.split())
    return "".join(c if c.isprintable() else f"[U+{ord(c):04X}]" for c in line).translate(_ENTITIES)


def _time(ms: int) -> str:
    seconds, fraction = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{fraction:03}"


def _render(
    transcript: Transcript,
    result: ValidatedSummary,
    labels: EpisodeLabels,
    *,
    revision: str | None = None,
) -> bytes:
    summary = result.summary
    # A quoted YAML property can itself be an active Obsidian link. Only put
    # identifier-shaped input in properties, never a free-form title or path.
    for value in (transcript.episode_id, transcript.transcript_id):
        if not re.fullmatch(r"(?:[\w-]+|sha256:[0-9a-f]{64})", value):
            raise SummaryError("Unsupported identifier for note properties")
    properties = {
        "episode_id": transcript.episode_id,
        "transcript_id": transcript.transcript_id,
        "task_id": summary.task_id,
        "transcript_hash": summary.transcript_hash,
        "summary_provider": "manual",
        "summary_language": summary.language,
        "podcast": None,
        "date": None,
        "source_url": None,
        "duration_ms": None,
        "languages": [],
        "tags": ["podcast"],
    }
    if revision is not None:
        properties["summary_revision"] = revision
    lines = [
        "---",
        *(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in properties.items()),
        "---",
        "",
        f"# {_literal(labels.title)}" if labels.title else "# Podcast 摘要",
        "",
    ]
    if labels.show is not None:
        lines.extend([f"節目：{_literal(labels.show)}", ""])
    cited = {location.segment_id for location in result.locations}
    anchors = {s.id: f"seg-{i}" for i, s in enumerate(transcript.segments, 1) if s.id in cited}

    def entry(text: str, ids: list[str]) -> None:
        links = " ".join(f"[[#^{anchors[i]}|來源 {anchors[i][4:]}]]" for i in ids)
        lines.extend([f"{_literal(text)} {links}", ""])

    def points(title: str, items: Iterable[Point]) -> None:
        lines.extend([f"## {title}", ""])
        for point in items:
            entry(point.text, point.segment_ids)

    points("TL;DR", summary.tldr)
    points("執行摘要", summary.executive_summary)
    points("詳細摘要", summary.detailed_summary)
    points("核心觀點", summary.key_points)
    if summary.chapters:
        lines.extend(["## 章節", ""])
        for chapter in summary.chapters:
            entry(f"{chapter.title}：{chapter.summary}", chapter.segment_ids)
    if summary.concepts:
        lines.extend(["## 概念", ""])
        for concept in summary.concepts:
            entry(f"{concept.term}：{concept.source_explanation}", concept.segment_ids)
            if concept.ai_context:
                lines.extend([f"AI 補充：{_literal(concept.ai_context)}", ""])
    if summary.claims:
        lines.extend(["## 主張與證據", ""])
        for claim in summary.claims:
            entry(
                f"{claim.speaker or '講者未標示'}（{claim.verification_status}）：{claim.claim}",
                claim.evidence_segment_ids,
            )
    if summary.quotes:
        lines.extend(["## 引文", ""])
        for quote in summary.quotes:
            entry(quote.quote, quote.segment_ids)
            if quote.translation:
                lines.extend([f"AI 翻譯 · {_literal(quote.translation)}", ""])
    for title, items in (
        ("參考資料", summary.references),
        ("分析", summary.critical_analysis),
        ("實務應用", summary.actionable_insights),
        ("待查證問題", summary.open_questions),
    ):
        if items:
            points(title, items)
    lines.extend(["## 引用原文", "", "以下為原始段落的時間範圍，不是逐字時間。", ""])
    for s in transcript.segments:
        if s.id in anchors:
            lines.extend(
                [
                    f"{_time(s.start_ms)}–{_time(s.end_ms)} · {_literal(s.id)} · "
                    f"{_literal(s.raw_text)} ^{anchors[s.id]}",
                    "",
                ]
            )
    # The generated portion ends at the heading, not the blank writing area.
    lines.append("## 我的筆記")
    return "\n".join(lines).encode()


def _matches(path: Path, generated: bytes) -> bool:
    # Read only the generated prefix; the user's free-form suffix is irrelevant.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SummaryError("Export destination is not a regular note")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(len(generated)) == generated and stream.read(1) in (b"\n", b"")
    finally:
        os.close(fd)


def check_export_root(root: Path) -> Path:
    """Resolve the spelling of a trusted existing export directory without following links."""
    root = root.absolute()
    if (
        ".." in root.parts
        or any(p.is_symlink() for p in (root, *root.parents))
        or not root.is_dir()
    ):
        raise SummaryError("Export directory must exist without symlinks or traversal")
    return root


def export_note(
    task_id: str, transcript_path: Path, data_dir: Path, root: Path, *, revision: str | None = None
) -> tuple[Path, bool]:
    """Use a private existing export root trusted against concurrent path changes."""
    root = check_export_root(root)
    transcript, result = load_export_source(task_id, transcript_path, data_dir, revision=revision)
    labels = load_episode_labels(data_dir, task_id, transcript.episode_id)
    generated = _render(transcript, result, labels, revision=revision)
    note, reused = _publish_note(transcript, labels, generated, root)
    try:
        record_export(data_dir / "summary-tasks" / task_id, task_id, note, revision)
    except (OSError, ValueError):
        _LOG.warning(
            "Note exported, but its local receipt could not be saved; export again to record it"
        )
    return note, reused


def _publish_note(
    transcript: Transcript, labels: EpisodeLabels, generated: bytes, root: Path
) -> tuple[Path, bool]:
    slugs = (
        re.sub(r"[\W_]+", "-", name or "")[:24].strip("-") for name in (labels.title, labels.show)
    )
    slug = next((candidate for candidate in slugs if candidate), "")
    digest = hashlib.sha256(transcript.episode_id.encode()).hexdigest()
    stem = f"Episode-{slug}-{digest}" if slug else f"Episode-{digest}"
    available: list[Path] = []
    for version in range(1, 33):
        path = root / (f"{stem}.md" if version == 1 else f"{stem}-v{version}.md")
        try:
            if _matches(path, generated):
                return path, True
        except FileNotFoundError:
            available.append(path)
    if available:
        with tempfile.NamedTemporaryFile(dir=root) as tmp:
            tmp.write(generated + b"\n\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            for path in available:
                try:
                    os.link(tmp.name, path)
                except FileExistsError:
                    if _matches(path, generated):
                        return path, True
                else:
                    return path, False
    raise SummaryError("No available export version; existing notes were left intact")
