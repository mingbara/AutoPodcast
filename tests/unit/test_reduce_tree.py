"""Offline resumable multi-level consolidation of synthetic summaries."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.summaries.map_reduce import map_import, map_prepare
from autopodcast.summaries.summary_tasks import prepare


def test_tree_reuses_completed_nodes_and_cannot_expand_child_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    transcript = tmp_path / "source.json"
    transcript.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "episode_id": "synthetic-ep",
                "transcript_id": "synthetic-tr",
                "asr_model": "fake",
                "segments": [
                    {
                        "id": f"s{i:03d}",
                        "start_ms": i * 1000,
                        "end_ms": (i + 1) * 1000,
                        "raw_text": f"Synthetic passage {i}. " + "a" * 4300,
                    }
                    for i in range(17)
                ],
            }
        ),
        encoding="utf-8",
    )
    task = prepare(transcript, data, "en")
    root_manifest = json.loads((task.path / "manifest.json").read_bytes())
    assert len(root_manifest["chunk_ids"]) == 17
    response = tmp_path / "response.json"
    selection = ("--transcript", str(transcript), "--data-dir", str(data))

    def call(action: str, *args: str, code: int = 0) -> str:
        result = CliRunner().invoke(app, ["summary", action, task.task_id, *args, *selection])
        assert result.exit_code == code, (result.output, result.exception)
        return result.output

    def write_response(manifest: dict[str, object], segment: str, *, text: str = "Summary") -> None:
        paragraph = {"text": text, "segment_ids": [segment]}
        result = {
            name: manifest[name]
            for name in (
                "schema_version",
                "task_id",
                "episode_id",
                "transcript_hash",
                "language",
            )
        }
        result["coverage"] = {"status": "complete", "chunk_ids": manifest["chunk_ids"]}
        result.update(
            {
                key: [paragraph]
                for key in (
                    "tldr",
                    "executive_summary",
                    "detailed_summary",
                    "key_points",
                )
            }
        )
        result.update(
            {
                key: []
                for key in (
                    "chapters",
                    "concepts",
                    "claims",
                    "quotes",
                    "references",
                    "critical_analysis",
                    "actionable_insights",
                    "open_questions",
                )
            }
        )
        response.write_text(json.dumps(result), encoding="utf-8")

    def forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError("offline tree commands must not launch Codex")

    monkeypatch.setattr("autopodcast.summary_cli.LocalCodex", forbid)
    assert "incomplete" in call("reduce-tree-prepare", code=1)
    for chunk in root_manifest["chunk_ids"]:
        package = map_prepare(task.task_id, transcript, data, chunk)
        manifest = json.loads((package / "manifest.json").read_bytes())
        segment = json.loads((package / "transcript.jsonl").read_bytes())["segment_id"]
        write_response(manifest, segment, text="Synthetic map " * 50)
        map_import(task.task_id, transcript, data, chunk, response)

    with monkeypatch.context() as context:
        context.setattr("autopodcast.map_reduce._TOTAL_LIMIT", 20000)
        assert "size limit" in call("reduce-prepare", code=1)

    visited = []
    while True:
        notice = json.loads(call("reduce-tree-prepare"))
        assert notice == json.loads(call("reduce-tree-prepare"))
        node = notice["node"]
        visited.append(node)
        package = Path(notice["package"])
        manifest = json.loads((package / "manifest.json").read_bytes())
        children = (package / "children.jsonl").read_bytes().splitlines()
        evidence = [
            json.loads(row) for row in (package / "evidence.jsonl").read_bytes().splitlines()
        ]
        assert 1 <= len(children) <= 4 and manifest["chunk_ids"] == notice["chunk_ids"]
        if node == "final":
            write_response(
                manifest, "s001"
            )  # Dropped by an ancestor, despite existing in raw input.
            assert "outside its validated child evidence" in call(
                "reduce-tree-import",
                node,
                str(response),
                code=1,
            )
        write_response(manifest, evidence[0]["segment_id"])
        assert "next pending" in call("reduce-tree-import", "wrong", str(response), code=1)
        saved = json.loads(call("reduce-tree-import", node, str(response)))
        if saved["complete"]:
            break
        result = Path(saved["validated"])
        assert (
            result.stat().st_mode & 0o777 == 0o600 and not (task.path / "validated.json").exists()
        )
        if len(visited) == 1:
            original = result.read_bytes()
            result.write_bytes(b"private corrupted result")
            message = call("reduce-tree-prepare", code=1)
            assert "Invalid ValidatedSummary" in message and "private corrupted" not in message
            result.write_bytes(original)
    assert visited == [
        "l01-001",
        "l01-002",
        "l01-003",
        "l01-004",
        "l02-001",
        "l01-005",
        "l02-002",
        "final",
    ]
    assert Path(saved["validated"]) == task.path / "validated.json"
    assert "already exists" in call("reduce-tree-prepare", code=1)
