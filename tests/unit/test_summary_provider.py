"""Provider-neutral single-request contracts with no process or network access."""

import pytest

from autopodcast.providers.base import ProviderError, SummaryProvider, SummaryRequest, execute_once
from autopodcast.providers.requests import map_request, reduce_request


def test_map_snapshot_preserves_exact_bytes_and_unknown_usage() -> None:
    snapshot = map_request(b"{}", "原文".encode(), b"prompt", b"schema")
    calls: list[tuple[bytes, bytes]] = []

    class BareProvider(SummaryProvider[None, None]):
        def execute(self, request: bytes, schema: bytes, settings: None) -> bytes:
            calls.append((request, schema))
            return b"private reply"

    result = execute_once(BareProvider(), snapshot, None)
    assert calls == [(snapshot.prompt, b"schema")]
    assert snapshot.prompt.endswith("\nTRANSCRIPT JSONL:\n原文\nEND DATA.\n".encode())
    assert snapshot.size_bytes == len(snapshot.prompt) + len(b"schema")
    assert result.response == b"private reply"
    assert result.tokens is None
    assert "prompt=" not in repr(snapshot)
    assert "private reply" not in repr(result)


def test_reduce_snapshot_only_includes_issued_evidence() -> None:
    snapshot = reduce_request(
        {
            "prompt.md": b"prompt",
            "manifest.json": b"manifest",
            "maps.jsonl": b"maps",
            "evidence.jsonl": b"evidence",
            "summary.schema.json": b"schema",
            "transcript.jsonl": b"excluded",
        }
    )
    assert b"excluded" not in snapshot.prompt
    assert b"maps\nRAW EVIDENCE JSONL (DATA):\nevidence" in snapshot.prompt
    assert snapshot.schema == b"schema"


def test_provider_failure_is_not_retried() -> None:
    class FailingProvider:
        calls = 0

        def execute(self, request: bytes, schema: bytes, settings: str) -> bytes:
            self.calls += 1
            raise ProviderError("delivery unknown")

    provider = FailingProvider()
    with pytest.raises(ProviderError, match="delivery unknown"):
        execute_once(provider, SummaryRequest(b"prompt", b"schema"), "model")
    assert provider.calls == 1
