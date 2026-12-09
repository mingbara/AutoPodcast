"""Record the last successful local export without modifying the note itself."""

import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

from autopodcast.storage.artifacts import replace_local_file
from autopodcast.storage.json_input import JSONInputError, parse_json, read_bounded
from autopodcast.summaries.summary import Contract, Hash, SummaryError, TaskID


class ExportReceipt(Contract):
    version: Literal[1]
    task_id: TaskID
    path: str = Field(min_length=1, max_length=4096)
    revision: Hash | None
    device: int = Field(ge=0)
    inode: int = Field(gt=0)
    recorded_at: str = Field(max_length=40)


def record_export(task: Path, task_id: str, note: Path, revision: str | None) -> None:
    info = note.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Exported note is no longer a regular file")
    receipt = ExportReceipt(
        version=1,
        task_id=task_id,
        path=str(note),
        revision=revision,
        device=info.st_dev,
        inode=info.st_ino,
        recorded_at=datetime.now(UTC).isoformat(),
    )
    replace_local_file(task / "last-export.json", receipt.model_dump_json().encode())


def export_status(task: Path, task_id: str) -> dict[str, object]:
    try:
        receipt = parse_json(ExportReceipt, read_bounded(task / "last-export.json", 32768))
    except FileNotFoundError:
        return {"state": "not_recorded"}
    except JSONInputError:
        raise SummaryError("Invalid local export receipt") from None
    path = Path(receipt.path)
    if receipt.task_id != task_id or not path.is_absolute() or ".." in path.parts:
        raise SummaryError("Invalid local export receipt identity or path")
    state = "available"
    try:
        for parent in reversed(path.parents):
            if not stat.S_ISDIR(parent.lstat().st_mode):
                state = "changed"
                break
        else:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (
                receipt.device,
                receipt.inode,
            ):
                state = "changed"
    except FileNotFoundError:
        state = "missing"
    except OSError:
        state = "unavailable"
    return {
        "state": state,
        "path": receipt.path,
        "recorded_at": receipt.recorded_at,
        "revision": receipt.revision,
    }
