"""Synthetic offline tests for the single-map cloud consent boundary."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

import autopodcast.codex.codex_provider as codex_provider
import autopodcast.commands.summary_cli as summary_cli
from autopodcast.cli import app
from autopodcast.codex.codex_process import ProcessError, ProcessFailure
from autopodcast.codex.codex_process import run_bounded as real_run_bounded
from autopodcast.codex.codex_provider import (
    CodexCancelled,
    CodexError,
    LocalCodex,
    Settings,
    run_map,
)
from autopodcast.codex.codex_usage import UsageAttempt
from autopodcast.summaries.summary_tasks import prepare


@pytest.fixture
def task(tmp_path: Path) -> tuple[Path, Path, str]:
    source = tmp_path / "transcript.json"
    source.write_bytes((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    data = tmp_path / "data"
    result = prepare(source, data, "zh-TW")
    return source, data, result.task_id


class FakeRunner:
    def __init__(self, response: bytes = b"{}", error: bool = False) -> None:
        self.response, self.error = response, error
        self.calls = 0

    def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
        self.calls += 1
        assert b"c001" in request and b"s0001" in request
        assert b"$defs" in schema
        assert settings == Settings("gpt-6-luna", "medium")
        if self.error:
            raise CodexError("Simulated provider failure")
        return self.response


def response(task: tuple[Path, Path, str]) -> bytes:
    source, data, task_id = task
    manifest = json.loads((data / "summary-tasks" / task_id / "manifest.json").read_bytes())
    point = {"text": "合成摘要", "segment_ids": ["s0001"]}
    value = {
        key: manifest[key]
        for key in ("schema_version", "task_id", "episode_id", "transcript_hash", "language")
    }
    value.update(
        coverage={"status": "complete", "chunk_ids": ["c001"]},
        tldr=[point],
        executive_summary=[point],
        detailed_summary=[point],
        key_points=[point],
        chapters=[],
        concepts=[],
        claims=[],
        quotes=[{"quote": "AI Agent", "segment_ids": ["s0001"]}],
        references=[],
        critical_analysis=[],
        actionable_insights=[],
        open_questions=[],
    )
    assert source.exists()
    return json.dumps(value, ensure_ascii=False).encode()


@pytest.mark.parametrize("usage_events", [False, True])
@pytest.mark.parametrize(
    ("failure", "message", "call_count"),
    [
        (None, "", 4),
        ("closure", "Nix dependency lookup failed: Process exited unsuccessfully", 1),
        ("version", "offline version check failed: Process exited unsuccessfully", 2),
        ("login", "offline ChatGPT login check returned invalid UTF-8", 3),
        ("execution", "execution failed: Process exceeded its time limit; delivery unknown", 4),
        ("nonzero", "execution failed: Process exited unsuccessfully; delivery unknown", 4),
        ("interrupt", "execution interrupted; delivery unknown; usage may have been incurred", 4),
        ("missing", "response collection failed", 4),
        ("cleanup", "cleanup failed after execution was attempted; delivery unknown", 4),
    ],
)
def test_actual_provider_runs_fake_program_once(
    task: tuple[Path, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str | None,
    message: str,
    call_count: int,
    usage_events: bool,
) -> None:
    source, data, task_id = task
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text("synthetic auth placeholder")
    monkeypatch.setenv("CODEX_HOME", str(home / ".." / home.name))
    monkeypatch.setattr("autopodcast.codex_provider.os.geteuid", lambda: 1000)
    if failure == "cleanup":

        class FailingCleanup(tempfile.TemporaryDirectory[str]):
            def cleanup(self) -> None:
                super().cleanup()
                if Path(self.name).name.startswith("autopodcast-codex-"):
                    raise OSError("private sentinel")

        monkeypatch.setattr(
            "autopodcast.codex_provider.tempfile.TemporaryDirectory", FailingCleanup
        )
    fake_codex = "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-fake/bin/codex"
    fake_cert = Path("/nix/store/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-fake-ca")
    original_resolve = Path.resolve

    def resolve(path: Path, *args: object, **kwargs: object) -> Path:
        if str(path) == "/etc/ssl/certs/ca-certificates.crt":
            return fake_cert
        return original_resolve(path)

    monkeypatch.setattr(Path, "resolve", resolve)
    prlimit = shutil.which("prlimit")
    if prlimit is None:
        pytest.skip("Linux prlimit is not available")
    tools = {
        "codex": fake_codex,
        "nix-store": "/fake/nix-store",
        "prlimit": prlimit,
        "bwrap": "/fake/bwrap",
    }
    monkeypatch.setattr("autopodcast.codex_provider.shutil.which", lambda name: tools.get(name))
    expected = response(task)
    calls: list[list[str]] = []
    script = tmp_path / "fake_codex.py"
    script.write_text(
        "import pathlib,sys\n"
        "data = sys.stdin.buffer.read()\n"
        "assert b'TRANSCRIPT JSONL:' in data and b's0001' in data\n"
        "pathlib.Path(sys.argv[1]).write_bytes(pathlib.Path(sys.argv[2]).read_bytes())\n"
        'print(\'{"type":"item.completed","text":"private sentinel"}\')\n'
        'print(\'{"type":"turn.completed","usage":{"input_tokens":1000,\'\n'
        '      \'"cached_input_tokens":200,"output_tokens":500,"reasoning_output_tokens":10}}\')\n'
        "print('private diagnostics', file=sys.stderr)\n"
    )
    response_file = tmp_path / "fake-response.json"
    response_file.write_bytes(expected)

    def execute(command: list[str], **kwargs: object) -> bytes:
        calls.append(command)
        if command[-1] == "--version":
            assert command[0] == "/fake/bwrap" and "--share-net" not in command
            if failure == "version":
                raise ProcessError(ProcessFailure.NONZERO_EXIT)
            return b"codex-cli 0.167.0\n"
        if command[-2:] == ["login", "status"]:
            assert command[0] == "/fake/bwrap" and "--share-net" not in command
            return b"\xffprivate sentinel" if failure == "login" else b"Logged in using ChatGPT\n"
        if command[0] == "/fake/nix-store":
            if failure == "closure":
                raise ProcessError(ProcessFailure.NONZERO_EXIT)
            return (
                "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-fake\n" + str(fake_cert) + "\n"
            ).encode()
        assert command[0] == "/fake/bwrap"
        assert "--share-net" in command and "--ignore-user-config" in command
        assert "--sandbox" in command and "read-only" in command
        assert 'model_provider="openai"' in command
        assert 'forced_login_method="chatgpt"' in command
        assert 'model_reasoning_effort="medium"' in command and "gpt-6-luna" in command
        assert str(home) in command and command.count("--disable") == len(codex_provider._DISABLED)
        state_index = command.index("CODEX_SQLITE_HOME")
        assert command[state_index - 1 : state_index + 2] == [
            "--setenv",
            "CODEX_SQLITE_HOME",
            "/work/state",
        ]
        assert 'log_dir="/work/state"' in command
        assert kwargs["file_size_limit"] == 16 * 1024 * 1024
        assert kwargs["max_output"] == 512 * 1024
        assert kwargs["separate_stderr"] is usage_events
        assert ("--json" in command) is usage_events
        assert ('service_tier="default"' in command) is usage_events
        output_dir = Path(command[command.index("/work/output") - 1])
        assert isinstance(kwargs["stdin_path"], Path)
        assert isinstance(kwargs["cwd"], Path)
        if failure == "execution":
            raise ProcessError(ProcessFailure.TIMEOUT)
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "missing":
            return (
                b'{"type":"turn.completed","usage":'
                b'{"input_tokens":4,"cached_input_tokens":0,"output_tokens":1}}\n'
            )
        child = [sys.executable, str(script), str(output_dir / "response.json"), str(response_file)]
        if failure == "nonzero":
            child = [sys.executable, "-c", "print('private sentinel'); raise SystemExit(7)"]
        return real_run_bounded(
            child,
            env={},
            prlimit=Path(prlimit),
            timeout=5,
            max_output=1024,
            stdin_path=kwargs["stdin_path"],
            cwd=kwargs["cwd"],
            separate_stderr=usage_events,
        )

    monkeypatch.setattr(codex_provider, "run_bounded", execute)

    def invoke() -> Path:
        return run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium", usage_events=usage_events),
            LocalCodex(),
            confirm=lambda _: True,
            included_only=True,
        )

    if failure is None:
        output = invoke()
        assert json.loads(output.read_bytes())["summary"]["task_id"] == task_id
    else:
        with pytest.raises(CodexError, match=message) as exc:
            invoke()
        assert "private sentinel" not in str(exc.value)
        assert not (data / "summary-tasks" / task_id / "map-results/c001.json").exists()
    assert len(calls) == call_count
    assert sum("--share-net" in cmd for cmd in calls) == int(call_count == 4)
    assert (home / "auth.json").read_text() == "synthetic auth placeholder"
    [receipt] = list((data / "summary-tasks" / task_id / "codex-usage").glob("*.json"))
    assert receipt.stat().st_mode & 0o777 == 0o600
    raw = receipt.read_bytes()
    assert b"private sentinel" not in raw and b"private diagnostics" not in raw
    saved = json.loads(raw)
    assert saved["state"] == ("response_received" if failure is None else "failed")
    assert saved["requested_model"] == "gpt-6-luna"
    assert saved["requested_speed"] == ("standard" if usage_events else "default")
    if usage_events and failure in {None, "missing", "cleanup"}:
        assert saved["tokens"]["input_tokens"] == (4 if failure == "missing" else 1000)
        assert saved["reference_price"]["credits"]
    else:
        assert saved["tokens"] is None and saved["reference_price"] is None


def test_relative_codex_home_refused_before_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "operator-home"
    home.mkdir()
    (home / "auth.json").write_text("synthetic auth placeholder")
    work = home / "nested"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("CODEX_HOME", "..")
    monkeypatch.setattr("autopodcast.codex_provider.os.geteuid", lambda: 1000)
    monkeypatch.setattr(
        "autopodcast.codex_provider.shutil.which",
        lambda _: "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-fake/bin/mock",
    )
    resolve = Path.resolve

    def fake_resolve(path: Path) -> Path:
        if path == Path("/etc/ssl/certs/ca-certificates.crt"):
            return Path("/nix/store/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-fake-ca")
        return resolve(path)

    def forbid_preflight(*args: object, **kwargs: object) -> bytes:
        raise AssertionError("must not start any subprocess")

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    monkeypatch.setattr(codex_provider, "run_bounded", forbid_preflight)
    with pytest.raises(CodexError, match="absolute path"):
        LocalCodex().execute(b"synthetic", b"{}", Settings("gpt-6-luna", "medium"))


def test_without_scoped_consent_never_calls_runner(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    runner = FakeRunner()
    settings = Settings("gpt-6-luna", "medium")

    def unexpected_confirmation(_: int) -> bool:
        raise AssertionError("must not prompt without billing confirmation")

    with pytest.raises(CodexError, match="required"):
        run_map(
            task_id,
            "c001",
            source,
            data,
            settings,
            runner,
            confirm=unexpected_confirmation,
            included_only=False,
        )
    assert not (data / "summary-tasks" / task_id / "maps").exists()
    with pytest.raises(CodexCancelled, match="no Codex process was started"):
        run_map(
            task_id,
            "c001",
            source,
            data,
            settings,
            runner,
            confirm=lambda _: False,
            included_only=True,
        )
    assert runner.calls == 0


def test_fake_success_publishes_one_validated_map(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    before = source.read_bytes()
    runner = FakeRunner(response(task))
    path = run_map(
        task_id,
        "c001",
        source,
        data,
        Settings("gpt-6-luna", "medium"),
        runner,
        confirm=lambda _: True,
        included_only=True,
    )
    saved = json.loads(path.read_bytes())
    assert runner.calls == 1 and saved["locations"][0]["segment_id"] == "s0001"
    assert source.read_bytes() == before

    def unexpected_confirmation(_: int) -> bool:
        raise AssertionError("must not prompt for a completed map")

    with pytest.raises(CodexError, match="already exists"):
        run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            confirm=unexpected_confirmation,
            included_only=True,
        )
    assert runner.calls == 1


def test_confirmation_does_not_reread_payload(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    runner = FakeRunner(response(task))
    settings = Settings("gpt-6-luna", "medium")
    raw = data / "summary-tasks" / task_id / "maps/c001/transcript.jsonl"
    original = b""

    def confirm(amount: int) -> bool:
        nonlocal original
        original = raw.read_bytes()
        assert amount > len(original)
        raw.write_bytes(b"modified during prompt")
        return True

    class SnapshotRunner(FakeRunner):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            assert original in request and b"modified during prompt" not in request
            raw.write_bytes(original)
            return super().execute(request, schema, settings)

    snapshot = SnapshotRunner(runner.response)
    run_map(task_id, "c001", source, data, settings, snapshot, confirm=confirm, included_only=True)
    assert snapshot.calls == 1


def test_result_created_during_confirmation_prevents_launch(task: tuple[Path, Path, str]) -> None:
    source, data, task_id = task
    output = data / "summary-tasks" / task_id / "map-results/c001.json"
    runner = FakeRunner()

    def confirm(_: int) -> bool:
        output.parent.mkdir()
        output.write_bytes(b"preserved")
        return True

    with pytest.raises(CodexError, match="already exists"):
        run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            confirm=confirm,
            included_only=True,
        )
    assert runner.calls == 0 and output.read_bytes() == b"preserved"


def test_metadata_heavy_chunk_can_reach_runner(tmp_path: Path) -> None:
    source = tmp_path / "transcript.json"
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/transcript-v1.json").read_bytes())
    first = fixture["segments"][0]
    fixture["segments"] = [
        dict(first, id=f"s{i:04d}", raw_text="AI Agent" if i == 1 else "", start_ms=i, end_ms=i + 1)
        for i in range(1, 3501)
    ]
    source.write_text(json.dumps(fixture))
    data = tmp_path / "data"
    prepared = prepare(source, data, "zh-TW")
    task = (source, data, prepared.task_id)
    runner = FakeRunner(response(task))
    run_map(
        prepared.task_id,
        "c001",
        source,
        data,
        Settings("gpt-6-luna", "medium"),
        runner,
        confirm=lambda _: True,
        included_only=True,
    )
    chunk = data / "summary-tasks" / prepared.task_id / "maps/c001/transcript.jsonl"
    assert chunk.stat().st_size > 256 * 1024
    assert runner.calls == 1


@pytest.mark.parametrize("kind", ["malformed", "invalid", "oversized", "failure", "wrong-quote"])
def test_fake_failure_does_not_publish(task: tuple[Path, Path, str], kind: str) -> None:
    source, data, task_id = task
    payload = response(task)
    if kind == "wrong-quote":
        value = json.loads(payload)
        value["quotes"][0]["quote"] = "not in transcript"
        payload = json.dumps(value).encode()
    elif kind == "invalid":
        payload = b"{}"
    elif kind == "malformed":
        payload = b'{"broken": "private sentinel"'
    elif kind == "oversized":
        payload = b"x" * (512 * 1024 + 1)
    runner = FakeRunner(payload, error=kind == "failure")
    with pytest.raises(CodexError) as error:
        run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            confirm=lambda _: True,
            included_only=True,
        )
    assert runner.calls == 1
    root = data / "summary-tasks" / task_id
    assert not (root / "map-results/c001.json").exists()
    saved = list(root.glob("unvalidated-c001-*.json"))
    assert "private sentinel" not in str(error.value)
    if kind in {"malformed", "invalid", "wrong-quote"}:
        [path] = saved
        assert path.read_bytes() == payload and path.stat().st_mode & 0o777 == 0o600
        assert "unvalidated response saved locally" in str(error.value)
        assert str(path) in str(error.value)
    else:
        assert not saved
    if kind == "wrong-quote":
        assert "quotes[0].segment_ids[0]" in str(error.value)
        assert "not in transcript" not in str(error.value)


def test_cli_repairs_rejected_map_offline_without_replacing_raw_copy(
    task: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, data, task_id = task
    root = data / "summary-tasks" / task_id
    value = json.loads(response(task))
    value["quotes"].append({"quote": "private sentinel", "segment_ids": ["s0001"]})
    rejected = json.dumps(value).encode()
    runner = FakeRunner(rejected)
    monkeypatch.setattr(summary_cli, "LocalCodex", lambda: runner)
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    options = ["--transcript", str(source), "--data-dir", str(data)]
    args = [
        "summary",
        "codex-map",
        task_id,
        "c001",
        *options,
        "--model",
        "gpt-6-luna",
        "--effort",
        "medium",
        "--included-only",
    ]
    for _ in range(2):
        result = CliRunner().invoke(app, args, input="y\n")
        assert result.exit_code == 1 and "quotes[1].quote" in result.stderr
        assert "private sentinel" not in result.output
    saved = sorted(root.glob("unvalidated-c001-*.json"))
    assert len(saved) == runner.calls == 2
    assert all(path.read_bytes() == rejected for path in saved)
    reduce = CliRunner().invoke(app, ["summary", "reduce-prepare", task_id, *options])
    assert reduce.exit_code == 1 and "incomplete" in reduce.stderr
    edited = json.loads(saved[0].read_bytes())
    edited["quotes"].pop()
    corrected = data.parent / "corrected.json"
    corrected.write_bytes(json.dumps(edited).encode())
    result = CliRunner().invoke(
        app, ["summary", "map-import", task_id, "c001", str(corrected), *options]
    )
    assert result.exit_code == 0, result.output
    assert runner.calls == 2
    validated = json.loads((root / "map-results/c001.json").read_bytes())
    assert validated["summary"] == edited
    assert all(path.read_bytes() == rejected for path in saved)


def test_save_failure_does_not_leak_content_or_mask_validation_error(
    task: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, data, task_id = task
    runner = FakeRunner(b"{}")

    def fail(*args: object) -> None:
        raise OSError("private sentinel")

    monkeypatch.setattr(codex_provider, "publish_new_file", fail)
    with pytest.raises(CodexError, match="Invalid Summary JSON.*could not save") as error:
        run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            confirm=lambda _: True,
            included_only=True,
        )
    assert "private sentinel" not in str(error.value) and runner.calls == 1
    root = data / "summary-tasks" / task_id
    assert not list(root.glob("unvalidated-*.json")) and not (root / "map-results").exists()


@pytest.mark.parametrize("failure", ["create", "finalize", "report", "provider-and-report"])
def test_usage_receipt_io_preserves_provider_boundary(
    task: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    source, data, task_id = task
    directory = data / "summary-tasks" / task_id / "codex-usage"
    if failure == "create":
        directory.touch()
    if failure == "finalize":

        def fail_finish(*args: object, **kwargs: object) -> None:
            raise OSError("synthetic disk error")

        monkeypatch.setattr(UsageAttempt, "finish", fail_finish)

    class Runner(FakeRunner):
        def execute(self, request: bytes, schema: bytes, settings: Settings) -> bytes:
            [pending] = list(directory.glob("*.json"))
            assert pending.stat().st_mode & 0o777 == 0o600
            assert json.loads(pending.read_bytes())["state"] == "started"
            return super().execute(request, schema, settings)

    reports: list[bool] = []

    def report(attempt: UsageAttempt, saved: bool) -> None:
        reports.append(saved)
        if failure in {"report", "provider-and-report"}:
            raise OSError("synthetic closed stderr")

    runner = Runner(response(task), error=failure == "provider-and-report")

    def invoke() -> Path:
        return run_map(
            task_id,
            "c001",
            source,
            data,
            Settings("gpt-6-luna", "medium"),
            runner,
            confirm=lambda _: True,
            included_only=True,
            report_usage=report,
        )

    if failure == "create":
        with pytest.raises(CodexError, match="no Codex call was made"):
            invoke()
        assert runner.calls == 0 and reports == []
        return
    if failure == "provider-and-report":
        with pytest.raises(CodexError, match="Simulated provider failure"):
            invoke()
    else:
        assert invoke().is_file()
    assert runner.calls == 1 and reports == [failure != "finalize"]
    [receipt] = list(directory.glob("*.json"))
    expected = {
        "finalize": "started",
        "report": "response_received",
        "provider-and-report": "failed",
    }
    assert json.loads(receipt.read_bytes())["state"] == expected[failure]


def test_cli_requires_billing_confirmation_and_interactive_consent(
    task: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, data, task_id = task
    runner = FakeRunner(response(task))
    monkeypatch.setattr(summary_cli, "LocalCodex", lambda: runner)
    args = [
        "summary",
        "codex-map",
        task_id,
        "c001",
        "--transcript",
        str(source),
        "--data-dir",
        str(data),
        "--model",
        "gpt-6-luna",
        "--effort",
        "medium",
    ]
    first = CliRunner().invoke(app, args)
    assert first.exit_code == 1 and runner.calls == 0
    piped = CliRunner().invoke(app, [*args, "--included-only"], input="y\n")
    assert piped.exit_code == 1 and runner.calls == 0 and "piped" in piped.output
    assert not (data / "summary-tasks" / task_id / "maps").exists()

    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    eof = CliRunner().invoke(app, [*args, "--included-only"], input="")
    assert eof.exit_code == 1 and runner.calls == 0
    second = CliRunner().invoke(app, [*args, "--included-only"], input="n\n")
    assert second.exit_code == 0 and runner.calls == 0 and "Cancelled" in second.output
    directory = data / "summary-tasks" / task_id / "codex-usage"
    assert not directory.exists()
    third = CliRunner().invoke(app, [*args, "--included-only"], input="y\n")
    assert third.exit_code == 0, third.output
    assert runner.calls == 1 and "gpt-6-luna" in third.output and "medium" in third.output
    assert "今天討論" not in third.output
    assert "Codex usage" in third.stderr and "Codex usage" not in third.stdout
    again = CliRunner().invoke(app, [*args, "--included-only"], input="y\n")
    assert again.exit_code == 1 and runner.calls == 1
    assert len(list(directory.glob("*.json"))) == 1
