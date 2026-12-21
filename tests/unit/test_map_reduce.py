"""Offline, synthetic multi-chunk manual map/reduce CLI."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.storage.artifacts import rename_new_directory
from autopodcast.summaries.map_reduce import _reduce_files, require_plan_field
from autopodcast.summaries.summary import SummaryError
from autopodcast.summaries.summary_tasks import _load_task
from autopodcast.summaries.summary_tasks import _read as original_read


def call(*args: str, ok: bool = True) -> str:
    result = CliRunner().invoke(app, ["summary", *args])
    assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
    return result.output


def test_incomplete_resume_plan_rejects_missing_chunk() -> None:
    with pytest.raises(SummaryError, match="Missing chunk"):
        require_plan_field({"task_id": "example", "next": "map", "total_chunks": 1}, "chunk")


def test_map_reduce_partial_resume_and_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "transcript.json"
    segments = [
        {
            "id": f"s{i}",
            "start_ms": i * 1000,
            "end_ms": (i + 1) * 1000,
            "raw_text": f"片段{i} " + "語" * 2660,
        }
        for i in range(3)
    ]
    segments[0]["raw_text"] = "片段0 " + "語" * 1000
    segments.insert(1, {"id": "extra", "start_ms": 400, "end_ms": 500, "raw_text": "uncited"})
    source.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "episode_id": "ep",
                "transcript_id": "tr",
                "asr_model": "fake",
                "segments": segments,
            },
            ensure_ascii=False,
        )
    )
    original = source.read_bytes()
    data = tmp_path / "data"
    task = json.loads(call("prepare", str(source), "--data-dir", str(data)))
    task_id = task["task_id"]
    root = Path(task["package"])
    manifest = json.loads((root / "manifest.json").read_bytes())
    assert manifest["chunk_ids"] == ["c001", "c002", "c003"]
    common = ("--transcript", str(source), "--data-dir", str(data))
    initial_entries = sorted(p.relative_to(root) for p in root.rglob("*"))
    status_args = ("map-status", task_id, *common)
    status = json.loads(call(*status_args))
    assert status == {
        "task_id": task_id,
        "validated_count": 0,
        "total_chunks": 3,
        "chunks": [
            {"chunk_id": chunk, "state": "pending", "unvalidated_responses": 0}
            for chunk in manifest["chunk_ids"]
        ],
    }
    resume = ("resume", task_id, *common)
    assert json.loads(call(*resume)) == {
        "task_id": task_id,
        "next": "map",
        "chunk": "c001",
        "validated_maps": 0,
        "total_chunks": 3,
    }
    assert sorted(p.relative_to(root) for p in root.rglob("*")) == initial_entries
    rejected = root / f"unvalidated-c002-{'a' * 32}.json"
    rejected.write_bytes(b"private rejected response sentinel")
    (root / f"unvalidated-c003-{'a' * 32}.json").symlink_to(rejected)
    (root / f"unvalidated-c003-{'b' * 32}.json").mkdir()
    (root / f"unvalidated-c999-{'a' * 32}.json").write_bytes(b"{}")
    (root / f"unvalidated-c002-{'0' * 32}.json").symlink_to(rejected)
    review = call(*resume, "--prepare-next", "--export-dir", str(tmp_path))
    assert "private rejected response sentinel" not in review
    assert json.loads(review) == {
        "task_id": task_id,
        "next": "review_map",
        "chunk": "c002",
        "validated_maps": 0,
        "total_chunks": 3,
        "path": str(rejected),
        "response_count": 1,
    }
    assert (
        "incomplete" in call("reduce-prepare", task_id, *common, ok=False)
        or not (root / "reduce").exists()
    )
    response = tmp_path / "response.json"
    response.write_text("{}")
    assert "not been prepared" in call(
        "map-import", task_id, "c001", str(response), *common, ok=False
    )
    assert not (root / "maps").exists()
    assert not (root / "map-results").exists()
    results = []
    for index, chunk in enumerate(manifest["chunk_ids"]):
        package = Path(json.loads(call("map-prepare", task_id, chunk, *common))["package"])
        if index == 0:
            assert "not been prepared" in call(
                "map-import", task_id, "c002", str(response), *common, ok=False
            )
            assert not (root / "maps/c002").exists()
            assert not (root / "map-results").exists()
        map_manifest = json.loads((package / "manifest.json").read_bytes())
        assert map_manifest["chunk_ids"] == [chunk]
        assert map_manifest["prompt_version"] == "manual-map-1"
        assert len((package / "transcript.jsonl").read_bytes().splitlines()) == (
            2 if index == 0 else 1
        )
        point = {"text": f"批次 {index}", "segment_ids": [f"s{index}"]}
        item = {
            k: manifest[k]
            for k in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
        }
        item.update(
            coverage={"status": "complete", "chunk_ids": [chunk]},
            tldr=[point],
            executive_summary=[point],
            detailed_summary=[point],
            key_points=[point],
            chapters=[],
            concepts=[],
            claims=[],
            quotes=[{"quote": f"片段{index}", "segment_ids": [f"s{index}"]}],
            references=[],
            critical_analysis=[],
            actionable_insights=[],
            open_questions=[],
        )
        response.write_text(json.dumps(item, ensure_ascii=False))
        if index == 0:
            bad = dict(item, quotes=[{"quote": "not present", "segment_ids": ["s0"]}])
            response.write_text(json.dumps(bad))
            call("map-import", task_id, chunk, str(response), *common, ok=False)
            assert not (root / "map-results" / f"{chunk}.json").exists()
            bad = dict(item, tldr=[{"text": "cross-chunk", "segment_ids": ["s1"]}])
            response.write_text(json.dumps(bad))
            call("map-import", task_id, chunk, str(response), *common, ok=False)
            response.write_text(json.dumps(item, ensure_ascii=False))
        validated = Path(
            json.loads(call("map-import", task_id, chunk, str(response), *common))["validated"]
        )
        before = validated.read_bytes()
        assert (
            Path(
                json.loads(call("map-import", task_id, chunk, str(response), *common))["validated"]
            )
            == validated
        )
        assert before == validated.read_bytes()
        report = call(*status_args)
        assert "private rejected response sentinel" not in report
        progress = json.loads(report)
        assert progress["validated_count"] == index + 1
        assert progress["chunks"] == [
            {
                "chunk_id": other,
                "state": (
                    "validated" if i <= index else "needs_review" if other == "c002" else "pending"
                ),
                "unvalidated_responses": int(other == "c002"),
            }
            for i, other in enumerate(manifest["chunk_ids"])
        ]
        results.append(item)
    saved_map = root / "map-results/c001.json"
    before = saved_map.read_bytes()
    corrupt = json.loads(before)
    corrupt["summary"]["quotes"][0]["quote"] = "fabricated"
    saved_map.write_text(json.dumps(corrupt))
    progress = json.loads(call(*status_args))
    assert progress["validated_count"] == 2
    assert progress["chunks"][0]["state"] == "invalid_result"
    assert json.loads(call(*resume, "--prepare-next")) == {
        "task_id": task_id,
        "next": "invalid_map",
        "chunk": "c001",
        "validated_maps": 2,
        "total_chunks": 3,
        "path": str(saved_map),
    }
    assert not (root / "reduce").exists()
    call("reduce-prepare", task_id, *common, ok=False)
    assert not (root / "reduce").exists()
    saved_map.write_bytes(before)
    (root / f"codex-reduce-response-{'0' * 32}.json").symlink_to(rejected)
    assert json.loads(call(*resume))["next"] == "reduce"
    assert not (root / "reduce").exists()
    loaded_task, loaded_manifest, loaded_transcript = _load_task(task_id, source, data)
    files = _reduce_files(loaded_task, loaded_manifest, loaded_transcript)
    content_only = len(files["maps.jsonl"]) + len(files["evidence.jsonl"])
    with monkeypatch.context() as context:
        context.setattr("autopodcast.map_reduce._TOTAL_LIMIT", content_only)
        assert "exceeds the size limit" in call("reduce-prepare", task_id, *common, ok=False)
        assert not (root / "reduce").exists()
    reduced = Path(json.loads(call("reduce-prepare", task_id, *common))["package"])
    assert (
        json.loads((reduced / "manifest.json").read_bytes())["prompt_version"] == "manual-reduce-1"
    )
    assert len((reduced / "maps.jsonl").read_bytes().splitlines()) == 3
    assert len((reduced / "evidence.jsonl").read_bytes().splitlines()) == 3
    final = results[0].copy()
    final["coverage"] = {"status": "complete", "chunk_ids": manifest["chunk_ids"]}
    outside = dict(final, tldr=[{"text": "unsupported", "segment_ids": ["extra"]}])
    response.write_text(json.dumps(outside))
    assert "outside validated map evidence" in call(
        "reduce-import", task_id, str(response), *common, ok=False
    )
    assert not (root / "validated.json").exists()

    draft = tmp_path / "repaired-reduce.json"
    repair = ("reduce-repair", task_id, str(response), *common, "--output", str(draft))
    assert "outside validated map evidence" in call(*repair, "--drop-unmatched", ok=False)
    response.write_text(json.dumps(final, ensure_ascii=False))
    assert "No quote mismatches" in call(*repair, ok=False)
    # One quote can be retargeted; the other exists in the transcript but was not sent.
    candidate = final | {
        "quotes": [
            {"quote": "片段0", "segment_ids": ["s1"]},
            {"quote": "uncited", "segment_ids": ["s0"]},
            {"quote": "片段2", "segment_ids": ["s2"]},
        ],
    }
    candidate_bytes = json.dumps(candidate, ensure_ascii=False).encode()
    response.write_bytes(candidate_bytes)
    evidence = reduced / "evidence.jsonl"
    before_evidence = evidence.read_bytes()
    tampered = b"[" + before_evidence[1:]
    evidence.write_bytes(tampered)
    assert "differs from validated maps" in call(*repair, "--drop-unmatched", ok=False)
    assert evidence.read_bytes() == tampered
    evidence.write_bytes(before_evidence)
    assert "quotes[1]" in call(*repair, ok=False)
    assert not draft.exists()
    args = (*repair[:-1], str(root / "validated.json"), "--drop-unmatched")
    assert "reserved" in call(*args, ok=False)
    alias = root / "reduce" / ".." / "validated.json"
    assert "traversal" in call(*repair[:-1], str(alias), "--drop-unmatched", ok=False)
    receipt = json.loads(call(*repair, "--drop-unmatched"))
    assert receipt["reassigned_quotes"] == receipt["dropped_quotes"] == 1
    expected_repair = final | {"quotes": [final["quotes"][0], candidate["quotes"][2]]}
    assert json.loads(draft.read_bytes()) == expected_repair
    assert "already exists" in call(*repair, "--drop-unmatched", ok=False)
    assert response.read_bytes() == candidate_bytes
    assert not (root / "validated.json").exists()

    reads = 0

    def replace_after_read(path: Path, limit: int) -> bytes:
        nonlocal reads
        result = original_read(path, limit)
        if path == draft:
            reads += 1
            altered = dict(final, tldr=[{"text": "changed", "segment_ids": ["unknown"]}])
            draft.write_text(json.dumps(altered))
        return result

    monkeypatch.setattr("autopodcast.map_reduce._read", replace_after_read)
    output = Path(json.loads(call("reduce-import", task_id, str(draft), *common))["validated"])
    assert reads == 1
    saved = json.loads(output.read_bytes())
    assert saved["summary"] == expected_repair and saved["locations"][0]["segment_id"] == "s0"
    assert source.read_bytes() == original
    output.write_bytes(b"private damaged summary sentinel")
    invalid = call(*resume, "--prepare-next", "--export-dir", str(tmp_path))
    assert "private damaged summary sentinel" not in invalid
    assert json.loads(invalid) == {
        "task_id": task_id,
        "next": "invalid_summary",
        "total_chunks": 3,
        "path": str(output),
    }
    assert output.read_bytes() == b"private damaged summary sentinel"


def test_map_status_requires_matching_transcript_and_real_results_directory(tmp_path: Path) -> None:
    source = tmp_path / "transcript.json"
    source.write_bytes((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    data = tmp_path / "data"
    task = json.loads(call("prepare", str(source), "--data-dir", str(data)))
    root = Path(task["package"])
    args = ("map-status", task["task_id"], "--transcript", str(source), "--data-dir", str(data))
    unchanged = source.read_bytes()
    source.write_bytes(unchanged + b"\n")
    assert "hash" in call(*args, ok=False)
    assert "hash" in call("resume", *args[1:], "--prepare-next", ok=False)
    assert not (root / "maps").exists()
    source.write_bytes(unchanged)
    (root / "map-results").symlink_to(tmp_path, target_is_directory=True)
    assert "real directory" in call(*args, ok=False)


def test_map_repair_requires_unique_excerpt_and_separate_import(tmp_path: Path) -> None:
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    fixture["segments"][0]["raw_text"] = "唯一引文 shared"
    fixture["segments"].append(
        {
            "id": "s0002",
            "start_ms": 9000,
            "end_ms": 9500,
            "raw_text": "shared",
        }
    )
    source = tmp_path / "source.json"
    source.write_text(json.dumps(fixture), encoding="utf-8")
    task = json.loads(call("prepare", str(source), "--data-dir", str(tmp_path)))
    root, task_id = Path(task["package"]), task["task_id"]
    common = ("--transcript", str(source), "--data-dir", str(tmp_path))
    rejected, draft = tmp_path / "rejected.json", tmp_path / "repaired.json"
    args = ("map-repair", task_id, "c001", str(rejected), "--output", str(draft), *common)
    assert "not been prepared" in call(*args, ok=False)
    call("map-prepare", task_id, "c001", *common)
    manifest = json.loads((root / "manifest.json").read_bytes())
    summary = {
        k: manifest[k]
        for k in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
    }
    point = [{"text": "Do not change this point", "segment_ids": ["s0001"]}]
    summary.update(
        coverage={"status": "complete", "chunk_ids": ["c001"]},
        tldr=point,
        executive_summary=point,
        detailed_summary=point,
        key_points=point,
        chapters=[],
        concepts=[],
        claims=[],
        references=[],
        critical_analysis=[],
        actionable_insights=[],
        open_questions=[],
        quotes=[
            {"quote": "唯一引文", "segment_ids": ["s0002"]},
            {"quote": "shared", "segment_ids": ["unknown"]},
            {"quote": "private unmatched sentinel", "segment_ids": ["s0001"]},
            {"quote": "shared", "segment_ids": ["s0002"]},
        ],
    )
    wrong_identity = summary | {"transcript_hash": "0" * 64}
    rejected.write_text(json.dumps(wrong_identity), encoding="utf-8")
    assert "does not match task" in call(*args, "--drop-unmatched", ok=False)
    wrong_point = summary | {"tldr": [{"text": "Unsupported", "segment_ids": ["unknown"]}]}
    rejected.write_text(json.dumps(wrong_point), encoding="utf-8")
    assert "Unknown or duplicate" in call(*args, "--drop-unmatched", ok=False)
    rejected.write_text(json.dumps(summary), encoding="utf-8")
    original = rejected.read_bytes()
    message = call(*args, ok=False)
    assert "quotes[1]" in message and "2 unresolved" in message
    assert "private unmatched sentinel" not in message and not draft.exists()
    receipt = json.loads(call(*args, "--drop-unmatched"))
    assert receipt["reassigned_quotes"] == 1 and receipt["dropped_quotes"] == 2
    assert draft.stat().st_mode & 0o777 == 0o600
    expected = summary | {
        "quotes": [
            {"quote": "唯一引文", "segment_ids": ["s0001"]},
            summary["quotes"][3],
        ]
    }
    assert json.loads(draft.read_bytes()) == expected
    assert not (root / "map-results").exists()
    assert "already exists" in call(*args, "--drop-unmatched", ok=False)
    rejected.write_text(json.dumps(summary | {"quotes": summary["quotes"][:1]}), encoding="utf-8")
    unique = tmp_path / "unique.json"
    assert (
        json.loads(
            call("map-repair", task_id, "c001", str(rejected), "--output", str(unique), *common)
        )["reassigned_quotes"]
        == 1
    )
    rejected.write_bytes(original)
    call("map-import", task_id, "c001", str(draft), *common)
    assert (root / "map-results/c001.json").is_file() and rejected.read_bytes() == original


def test_oversized_structures_rejected_before_model_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "transcript.json"
    source.write_bytes((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    data = tmp_path / "data"
    task = json.loads(call("prepare", str(source), "--data-dir", str(data)))
    call(
        "map-prepare", task["task_id"], "c001", "--transcript", str(source), "--data-dir", str(data)
    )
    response = tmp_path / "response.json"
    response.write_text(json.dumps({"segments": [None] * 9000}))

    def forbid_model_validation(*args: object, **kwargs: object) -> None:
        raise AssertionError("oversized JSON reached model validation")

    monkeypatch.setattr("autopodcast.summary.Summary.model_validate", forbid_model_validation)
    assert "Invalid Summary JSON" in call(
        "map-import",
        task["task_id"],
        "c001",
        str(response),
        "--transcript",
        str(source),
        "--data-dir",
        str(data),
        ok=False,
    )
    assert not (Path(task["package"]) / "map-results/c001.json").exists()
    transcript = json.loads(source.read_bytes())
    transcript["segments"] = [None] * 9000
    source.write_text(json.dumps(transcript))
    call("prepare", str(source), "--data-dir", str(data), ok=False)


def test_atomic_package_rename_does_not_replace_empty_existing_directory(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    target = tmp_path / "target"
    staging.mkdir()
    target.mkdir()
    (staging / "data").write_bytes(b"new")
    with pytest.raises(FileExistsError):
        rename_new_directory(staging, target)
    assert list(target.iterdir()) == []
    assert (staging / "data").read_bytes() == b"new"


def test_map_chunks_cannot_escape(tmp_path: Path) -> None:
    source = tmp_path / "transcript.json"
    source.write_bytes((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    data = tmp_path / "data"
    task = json.loads(call("prepare", str(source), "--data-dir", str(data)))
    output = call(
        "map-prepare",
        task["task_id"],
        "../escape",
        "--transcript",
        str(source),
        "--data-dir",
        str(data),
        ok=False,
    )
    assert "Unknown task chunk" in output and not (tmp_path / "escape").exists()
