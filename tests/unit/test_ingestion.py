"""Offline local-ingestion tests using synthetic file contents."""

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import TracebackType
from typing import IO, BinaryIO

import pytest
from typer.testing import CliRunner

import autopodcast.media.ingestion as ingestion
from autopodcast.cli import app
from autopodcast.media.ingestion import IngestionError, ingest_file


def test_repeat_import_succeeds_without_temporary_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"existing content")
    first = ingest_file(source, tmp_path / "data", max_bytes=1024)

    def no_space(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("autopodcast.ingestion.tempfile.NamedTemporaryFile", no_space)
    result = ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert result.reused
    assert result.sha256 == first.sha256
    assert result.path.read_bytes() == b"existing content"


def test_new_import_reports_full_disk_without_publishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"new content")

    def no_space(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("autopodcast.ingestion.tempfile.NamedTemporaryFile", no_space)
    with pytest.raises(IngestionError, match="No space left on device"):
        ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert list((tmp_path / "data" / "audio").iterdir()) == []


def test_source_change_between_hash_and_copy_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"before")
    original_hash = ingestion._hash_source

    def mutate_before_copy(
        incoming: BinaryIO, max_bytes: int, output: IO[bytes] | None = None
    ) -> tuple[str, int]:
        if output is not None:
            source.write_bytes(b"after!")
        return original_hash(incoming, max_bytes, output)

    # Isolate the second hash check even if metadata does not reveal a change.
    monkeypatch.setattr("autopodcast.ingestion._check_source", lambda *args: None)
    monkeypatch.setattr("autopodcast.ingestion._hash_source", mutate_before_copy)
    with pytest.raises(IngestionError, match="changed during ingestion"):
        ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert list((tmp_path / "data" / "audio").iterdir()) == []


def test_cleanup_failure_after_publication_is_reported_without_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"valid bytes")
    original_unlink = Path.unlink

    def fail_temp_unlink(path: Path, missing_ok: bool = False) -> None:
        if path.parent.name == "audio" and path.name.startswith("tmp"):
            raise PermissionError("simulated cleanup failure")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_temp_unlink)
    result = CliRunner().invoke(app, ["ingest", str(source), "--data-dir", str(tmp_path / "data")])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert Path(output["path"]).read_bytes() == b"valid bytes"
    assert output["cleanup_warning"] is True
    assert "cleanup" in caplog.text.lower()


def test_cleanup_failure_does_not_mask_publish_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"valid bytes")

    def fail_link(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    def fail_unlink(path: Path, missing_ok: bool = False) -> None:
        raise PermissionError("simulated cleanup failure")

    monkeypatch.setattr("autopodcast.ingestion.os.link", fail_link)
    monkeypatch.setattr(Path, "unlink", fail_unlink)
    with pytest.raises(IngestionError, match="No space left on device"):
        ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert "cleanup" in caplog.text.lower()


def test_ingest_and_reuse_without_replacing_existing_file(tmp_path: Path) -> None:
    source = tmp_path / "recording.bin"
    content = b"synthetic local fixture"
    source.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    first = ingest_file(source, tmp_path / "data", max_bytes=len(content))
    second = ingest_file(source, tmp_path / "data", max_bytes=len(content))

    assert first.sha256 == digest
    assert first.size_bytes == len(content)
    assert first.path == tmp_path / "data" / "audio" / digest
    assert first.path.read_bytes() == content
    assert first.path.stat().st_mode & 0o777 == 0o600
    assert not first.reused
    assert second.reused
    assert list(first.path.parent.iterdir()) == [first.path]
    assert source.read_bytes() == content


@pytest.mark.parametrize("contents", [b"", b"over limit"])
def test_reject_empty_and_oversized_input(tmp_path: Path, contents: bytes) -> None:
    source = tmp_path / "input"
    source.write_bytes(contents)
    with pytest.raises(IngestionError):
        ingest_file(source, tmp_path / "data", max_bytes=1)
    assert not (tmp_path / "data" / "audio").exists()


def test_reject_symlink_directory_and_fifo_without_blocking(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"data")
    symlink = tmp_path / "link"
    symlink.symlink_to(source)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for invalid in (symlink, tmp_path, fifo, tmp_path / "missing"):
        with pytest.raises(IngestionError):
            ingest_file(invalid, tmp_path / "data", max_bytes=1024)


def test_growing_source_is_limited_and_partial_copy_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"abc")
    original_open = ingestion._open_regular

    class GrowingReader:
        def __init__(self, incoming: BinaryIO) -> None:
            self.incoming = incoming
            self.grown = False

        def __enter__(self) -> "GrowingReader":
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            self.incoming.close()

        def fileno(self) -> int:
            return self.incoming.fileno()

        def read(self, size: int) -> bytes:
            chunk = self.incoming.read(size)
            if not self.grown:
                with source.open("ab") as writer:
                    writer.write(b"extra")
                self.grown = True
            return chunk

    monkeypatch.setattr("autopodcast.ingestion._CHUNK_SIZE", 1)
    monkeypatch.setattr(
        "autopodcast.ingestion._open_regular", lambda path: GrowingReader(original_open(path))
    )
    with pytest.raises(IngestionError, match="size limit"):
        ingest_file(source, tmp_path / "data", max_bytes=3)
    assert list((tmp_path / "data" / "audio").iterdir()) == []


def test_reject_symlink_audio_directory(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"valid bytes")
    data = tmp_path / "data"
    data.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (data / "audio").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(IngestionError, match="real directory"):
        ingest_file(source, data, max_bytes=1024)
    assert list(elsewhere.iterdir()) == []


def test_nonpositive_limit_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive"):
        ingest_file(tmp_path / "input", tmp_path / "data", max_bytes=0)
    assert not (tmp_path / "data").exists()


def test_existing_corrupt_file_is_not_replaced(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"valid bytes")
    store = tmp_path / "data" / "audio"
    store.mkdir(parents=True)
    destination = store / hashlib.sha256(source.read_bytes()).hexdigest()
    destination.write_bytes(b"corrupt")
    with pytest.raises(IngestionError, match="incorrect content"):
        ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert destination.read_bytes() == b"corrupt"
    assert list(store.iterdir()) == [destination]


def test_existing_symlink_is_never_followed(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"valid bytes")
    store = tmp_path / "data" / "audio"
    store.mkdir(parents=True)
    destination = store / hashlib.sha256(source.read_bytes()).hexdigest()
    destination.symlink_to(source)
    with pytest.raises(IngestionError, match="safely verify"):
        ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert destination.is_symlink()
    assert list(store.iterdir()) == [destination]


def test_publish_failure_removes_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"valid bytes")

    def fail_link(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("autopodcast.ingestion.os.link", fail_link)
    with pytest.raises(IngestionError):
        ingest_file(source, tmp_path / "data", max_bytes=1024)
    assert list((tmp_path / "data" / "audio").iterdir()) == []
    assert source.read_bytes() == b"valid bytes"


@pytest.mark.parametrize("action", ["cleanup", "corrupt", "remove", "replace"])
def test_link_removal_during_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"original")
    data = tmp_path / "data"
    stored = ingest_file(source, data, max_bytes=1024).path
    temp = stored.with_name("publisher-temp")
    temp.hardlink_to(stored)
    published = stored.stat()
    original_hash = ingestion._hash_source
    reads = 0

    def finish_publication(
        incoming: BinaryIO, max_bytes: int, output: IO[bytes] | None = None
    ) -> tuple[str, int]:
        nonlocal reads
        result = original_hash(incoming, max_bytes, output)
        if os.path.samestat(os.fstat(incoming.fileno()), published):
            reads += 1
            if reads == 1:
                if action in {"remove", "replace"}:
                    stored.unlink()
                    if action == "replace":
                        stored.write_bytes(b"tampered")
                else:
                    temp.unlink()
                if action == "corrupt":
                    metadata = stored.stat()
                    stored.write_bytes(b"tampered")
                    os.utime(stored, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        return result

    monkeypatch.setattr(ingestion, "_hash_source", finish_publication)
    if action == "corrupt":
        with pytest.raises(IngestionError, match="incorrect content"):
            ingest_file(source, data, max_bytes=1024)
        assert stored.read_bytes() == b"tampered"
    elif action in {"remove", "replace"}:
        with pytest.raises(IngestionError, match="incorrect content|cannot safely verify"):
            ingest_file(source, data, max_bytes=1024)
        assert temp.read_bytes() == b"original"
    else:
        assert ingest_file(source, data, max_bytes=1024).reused
    assert reads == 2


def test_concurrent_imports_publish_one_valid_copy(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"concurrent fixture")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(ingest_file, source, tmp_path / "data", max_bytes=1024) for _ in range(2)
        ]
        results = [future.result() for future in futures]
    assert sorted(result.reused for result in results) == [False, True]
    assert results[0].path == results[1].path
    assert results[0].path.read_bytes() == source.read_bytes()
    assert list(results[0].path.parent.iterdir()) == [results[0].path]


def test_cli_ingest_and_error(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.write_bytes(b"sample")
    runner = CliRunner()
    args = ["ingest", str(source), "--data-dir", str(tmp_path / "data"), "--max-mib", "1"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert output["sha256"] == hashlib.sha256(b"sample").hexdigest()
    assert output["size_bytes"] == 6
    assert output["reused"] is False
    assert output["cleanup_warning"] is False
    assert Path(output["path"]).read_bytes() == b"sample"
    assert json.loads(runner.invoke(app, args).stdout)["reused"] is True
    missing = runner.invoke(app, ["ingest", str(tmp_path / "missing")])
    assert missing.exit_code != 0
    assert "Ingestion failed" in missing.output
