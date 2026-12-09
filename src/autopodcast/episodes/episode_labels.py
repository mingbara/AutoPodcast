"""Optional, local-only display names for an episode workspace."""

import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import StringConstraints, field_validator

from autopodcast.storage.json_input import JSONInputError, parse_json, read_bounded
from autopodcast.summaries.summary import Contract, Hash, SummaryError, TaskID

FILENAME = "episode-display.json"
Label = Annotated[str, StringConstraints(min_length=1, max_length=120)]


class EpisodeLabels(Contract):
    title: Label | None = None
    show: Label | None = None

    @field_validator("title", "show")
    @classmethod
    def _single_line(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip() or any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value
        ):
            raise ValueError("Expected a single visible line")
        return value.strip()


class WorkspaceDisplay(Contract):
    version: Literal[1]
    task_id: TaskID
    audio_sha256: Hash
    labels: EpisodeLabels


def load_episode_labels(data_dir: Path, task_id: str, episode_id: str) -> EpisodeLabels:
    """Return local names only for the workspace's own task and audio identity."""
    try:
        data = read_bounded(data_dir / FILENAME, 4096)
    except FileNotFoundError:
        return EpisodeLabels()
    except JSONInputError:
        raise SummaryError("Cannot read local episode display metadata") from None
    try:
        record = parse_json(WorkspaceDisplay, data)
    except JSONInputError:
        raise SummaryError("Invalid local episode display metadata") from None
    if record.task_id != task_id:
        return EpisodeLabels()
    if episode_id != f"sha256:{record.audio_sha256}":
        raise SummaryError("Episode display metadata does not match the audio identity")
    return record.labels
