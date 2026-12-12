import json
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from autopodcast.cli import app
from autopodcast.codex.codex_usage import TokenCounts, UsageAttempt, completed_usage, estimate
from autopodcast.summaries.summary_tasks import prepare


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


def test_cli_usage_pages_retain_counts_and_do_not_leak_invalid_receipts(tmp_path: Path) -> None:
    transcript = Path(__file__).parents[1] / "fixtures" / "transcript-v1.json"
    task = prepare(transcript, tmp_path, "en")
    observed = UsageAttempt(task.path, "map", "c001", "gpt-6-luna", "medium", "standard")
    observed.finish(succeeded=True, tokens=completed_usage(event()))
    unknown = UsageAttempt(task.path, "reduce", None, "gpt-6-luna", "medium", "default")
    unknown.finish(succeeded=False, tokens=None)
    broken = observed.path.parent / ("0" * 32 + ".json")
    broken.write_bytes(b'{"private":"private sentinel"}')
    args = [
        "summary",
        "usage",
        task.task_id,
        "--transcript",
        str(transcript),
        "--data-dir",
        str(tmp_path),
    ]
    cursor = None
    rows = []
    for _ in range(3):
        page = CliRunner().invoke(
            app, [*args, "--limit", "1", *(["--after", cursor] if cursor else [])]
        )
        assert page.exit_code == 0 and "private sentinel" not in page.output
        data = json.loads(page.output)
        rows.extend(data["attempts"])
        cursor = data["next_after"]
    assert cursor is None and len(rows) == 3
    indexed = {row["request_id"]: row for row in rows}
    assert indexed[broken.stem]["state"] == "invalid_receipt"
    assert indexed[observed.path.stem] == observed.receipt.contents()
    assert indexed[unknown.path.stem]["tokens"] is None
    assert indexed[unknown.path.stem]["reference_price"] is None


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
