import json
from decimal import Decimal

import pytest

from autopodcast.codex_usage import TokenCounts, completed_usage, estimate


def event(**updates: object) -> bytes:
    value = {"input_tokens": 1000, "cached_input_tokens": 200, "output_tokens": 500}
    return json.dumps({"type": "turn.completed", "usage": value | updates}).encode() + b"\n"


def test_counts_and_credit_reference() -> None:
    counts = completed_usage(
        b'{"type":"item.completed","text":"private"}\n'
        + event(
            cache_write_input_tokens=80,
            reasoning_output_tokens=50,
        )
    )
    assert counts == TokenCounts(
        input_tokens=1000,
        cached_input_tokens=200,
        output_tokens=500,
        cache_write_input_tokens=80,
        reasoning_output_tokens=50,
    )
    price = estimate("gpt-6-luna", "standard", counts)
    assert price is not None and Decimal(price.credits) == Decimal("0.0083")
    assert estimate("gpt-6-luna", "default", counts) is None
    assert estimate("unsupported-model", "standard", counts) is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not JSON",
        b'{"type":"turn.completed"}',
        b'{"type":"turn.completed","usage":{"input_tokens":2,"input_tokens":3,"cached_input_tokens":1,"output_tokens":1}}',
        event() + event(),
        event(input_tokens=True),
        event(output_tokens=-1),
        event(input_tokens=2**63),
        event(cached_input_tokens=1001),
        event(reasoning_output_tokens=501),
        event(input_tokens=0, cached_input_tokens=0, output_tokens=0),
    ],
)
def test_no_fabricated_counts(data: bytes) -> None:
    assert completed_usage(data) is None
