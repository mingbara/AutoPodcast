"""Offline Gateway recovery and a separately gated synthetic compatibility check."""

import html
import json
import os
import re
import sys
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

import httpx2
import pytest
from typer.testing import CliRunner

import autopodcast.episodes.gateway_summary as pipeline
from autopodcast.cli import app
from autopodcast.codex.codex_usage import UsageAttempt
from autopodcast.commands import provider_cli, summary_cli
from autopodcast.episodes.episode import (
    EpisodeError,
    advance_episode,
    create_workspace,
    episode_status,
    episode_summary_target,
)
from autopodcast.episodes.episode_preview import open_episode_preview
from autopodcast.episodes.gateway_episode import EpisodeScope, run_episode
from autopodcast.episodes.gateway_summary import GatewayApproval, run_gateway_next
from autopodcast.episodes.summary_plan import supervised_plan
from autopodcast.providers.gateway import MODEL, URL, Format, GatewayError, GatewaySettings
from autopodcast.providers.gateway_usage import GatewayReceipt, Stage
from autopodcast.speech.asr import ASRSegment
from autopodcast.storage.artifacts import publish_new_file
from autopodcast.summaries.direct import direct_import
from autopodcast.summaries.map_reduce import map_import, reduce_prepare
from autopodcast.summaries.summary import SummaryError

SETTINGS = GatewaySettings("https://gateway.example/v1", "private-test-key", "podcast/summary")


def _workspace(
    tmp_path: Path, *, multi: bool = False, readings: bool = False, sources: tuple[str, ...] = ()
) -> tuple[Path, Path]:
    class Synthetic:
        model_id = "synthetic"
        checkpoint_key = "synthetic-v1"

        def transcribe(self, pcm: bytes) -> list[ASRSegment]:
            return [
                ASRSegment(
                    i * 500,
                    (i + 1) * 500,
                    _reading(i, multi)
                    if readings
                    else (sources[i] if sources else f"Excerpt {i + 1}. 观察气温。" + "x" * 4100),
                )
                for i in range(len(sources) or (2 if multi else 1))
            ]

    source = tmp_path / "source.wav"
    with wave.open(str(source), "wb") as f:
        f.setparams((1, 1, 16000, 0, "NONE", ""))
        f.writeframes(b"\x81" * 16000)
    workspace = create_workspace(
        source, tmp_path / "episode", "x-asr", "zh-TW" if sources else "en"
    )
    advance_episode(workspace, lambda _: Synthetic())
    (task,) = (workspace / "summary-tasks").iterdir()
    return workspace, task


def _reply(task: Path, chunk: str | None = None, *, invalid: bool = False) -> str:
    manifest = json.loads((task / "manifest.json").read_bytes())
    chunks = [chunk] if chunk else manifest["chunk_ids"]
    indices = [int(c[1:]) for c in chunks]
    ids = [f"segment-{i}" for i in indices]
    return json.dumps(
        {
            **{
                key: manifest[key]
                for key in (
                    "schema_version",
                    "task_id",
                    "episode_id",
                    "transcript_hash",
                    "language",
                )
            },
            **dict.fromkeys(
                ("tldr", "executive_summary", "detailed_summary", "key_points"),
                [{"text": "Synthetic summary", "segment_ids": ids}],
            ),
            **dict.fromkeys(
                (
                    "chapters",
                    "concepts",
                    "claims",
                    "references",
                    "critical_analysis",
                    "actionable_insights",
                    "open_questions",
                ),
                [],
            ),
            "coverage": {"status": "complete", "chunk_ids": chunks},
            "quotes": [
                {
                    "translation": None,
                    "segment_ids": ["segment-999" if invalid else ids[0]],
                }
            ],
        }
    )


def _response(content: str, model: str = "resolved-model") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "choices": [
                {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
            ],
            "model": model,
            "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        },
    )


def _blocked(workspace: Path, reason: str) -> None:
    with pytest.raises(SummaryError, match=reason):
        run_gateway_next(
            workspace,
            SETTINGS,
            httpx2.MockTransport(lambda _: pytest.fail()),
            confirm=lambda _: pytest.fail(),
        )
    with episode_summary_target(workspace) as target:
        assert supervised_plan(*target, allow_direct=False)["next"] == reason


@pytest.mark.parametrize("mode", ["json_schema", "json_object", "text"])
@pytest.mark.parametrize("invalid", [True, False])
def test_direct_validation_and_local_recovery(tmp_path: Path, mode: Format, invalid: bool) -> None:
    workspace, task = _workspace(tmp_path)
    approvals: list[GatewayApproval] = []

    def confirm(approval: GatewayApproval) -> bool:
        approvals.append(approval)
        with pytest.raises(EpisodeError, match="already in use"):
            episode_status(workspace)
        return True

    usage = task / "gateway-usage/direct.json"
    content = _reply(task, invalid=invalid)

    def send(post: httpx2.Request) -> httpx2.Response:
        assert json.loads(usage.read_bytes())["state"] == "started"
        assert "openai_reserved_tokens" not in json.loads(usage.read_bytes())
        assert "Excerpt 1." in json.loads(post.content)["messages"][1]["content"]
        return _response(content)

    def run() -> Path:
        return run_gateway_next(
            workspace,
            replace(SETTINGS, response_format=mode),
            httpx2.MockTransport(send),
            confirm=confirm,
        )

    if invalid:
        with pytest.raises(SummaryError, match="Unknown or duplicate quote"):
            run()
        assert not (task / "validated.json").exists()
        _blocked(workspace, "review_direct")
        draft = tmp_path / "draft.json"
        draft.write_text(_reply(task))
        with episode_summary_target(workspace) as target:
            direct_import(*target, draft)
    else:
        assert run() == task / "validated.json"
    assert (task / "gateway-direct-response.json").read_text() == content
    _blocked(workspace, "export")
    (approval,) = approvals
    assert approval.stage == "direct" and approval.task_id == task.name
    assert usage.stat().st_mode & 0o777 == 0o600
    receipt = json.loads(usage.read_bytes())
    assert "openai_reserved_tokens" not in receipt
    assert receipt["body_sha256"] == approval.scope.body_sha256
    assert receipt["state"] == "response_received" and receipt["duration_ms"] >= 0
    assert (
        receipt["reported_model"] == "resolved-model"
        and receipt["requested_model"] == SETTINGS.model
    )
    assert receipt["tokens"]["prompt_tokens"] == 12 and receipt["cost"] is None
    assert receipt["tokens"]["total_tokens"] is None
    assert all(
        value not in usage.read_text()
        for value in (SETTINGS.api_key, "Excerpt", "Synthetic summary")
    )
    notes = tmp_path / "notes"
    with pytest.raises(SummaryError, match="Export directory"):
        advance_episode(workspace, lambda _: pytest.fail(), export_dir=notes)
    notes.mkdir()
    advance_episode(workspace, lambda _: pytest.fail(), export_dir=notes)
    (note,) = notes.glob("*.md")
    assert "Synthetic summary" in note.read_text()
    assert len(list(usage.parent.iterdir())) == 1


@pytest.mark.parametrize("translation", ["中午開始下雨。", None])
def test_english_quote_in_chinese_summary(tmp_path: Path, translation: str | None) -> None:
    workspace, task = _workspace(tmp_path, sources=("Rain starts at noon.",))
    reply = json.loads(_reply(task))
    reply["tldr"][0]["text"] = "中午有雨。"
    reply["quotes"][0]["translation"] = translation

    def send(post: httpx2.Request) -> httpx2.Response:
        body = json.loads(post.content)
        schema = body["response_format"]["json_schema"]["schema"]
        assert set(schema["$defs"]["QuoteSelection"]["properties"]) == {
            "segment_ids",
            "translation",
        }
        assert "Quote" not in schema["$defs"]
        prompt = body["messages"][1]["content"]
        assert "Rain starts at noon." in prompt and "verbatim" not in prompt
        return _response(json.dumps(reply))

    path = run_gateway_next(workspace, SETTINGS, httpx2.MockTransport(send), confirm=lambda _: True)
    saved = json.loads(path.read_bytes())["summary"]
    assert saved["language"] == "zh-TW" and saved["tldr"] == reply["tldr"]
    expected = {"quote": "Rain starts at noon.", "segment_ids": ["segment-1"]}
    if translation:
        expected["translation"] = translation
    assert saved["quotes"] == [expected]
    with open_episode_preview(workspace) as (preview, _):
        (section,) = (section for section in preview.sections if section.id == "quotes")
        (entry,) = section.entries
        assert entry.text == "Rain starts at noon." and entry.translation == translation
        assert entry.segment_ids == ["segment-1"]
    assert json.loads((task / "gateway-direct-response.json").read_bytes()) == reply
    notes = tmp_path / "notes"
    notes.mkdir()
    advance_episode(workspace, lambda _: pytest.fail(), export_dir=notes)
    note = next(notes.glob("*.md")).read_text()
    assert "Rain starts at noon" in note
    assert ("AI 翻譯 · 中午開始下雨。" in note) == bool(translation)


def test_multilingual_map_reduce_preserves_originals(tmp_path: Path) -> None:
    sources = ("Rain starts at noon." * 210, "下午开始下雨。" * 200)
    translations = ("中午開始下雨。" * 210, "下午開始下雨。" * 200)
    workspace, task = _workspace(tmp_path, sources=sources)
    selections = [
        {"segment_ids": [f"segment-{i}"], "translation": text}
        for i, text in enumerate(translations, 1)
    ]

    def send(post: httpx2.Request) -> httpx2.Response:
        prompt = json.loads(post.content)["messages"][1]["content"]
        if "MAP SUMMARIES JSONL (DATA)" in prompt:
            assert all(source in prompt for source in sources)
            reply = json.loads(_reply(task))
            reply["quotes"] = [
                {**selections[1], "translation": "改寫的翻譯"},
                {**selections[0], "translation": None},
            ]
        else:
            (index,) = [i for i, source in enumerate(sources) if source in prompt]
            reply = json.loads(_reply(task, f"c{index + 1:03}"))
            reply["quotes"] = [selections[index]]
        reply["tldr"][0]["text"] = "各地降雨時間不同。"
        return _response(json.dumps(reply))

    expected = [
        {**selection, "quote": source}
        for selection, source in zip(selections, sources, strict=True)
    ]
    for name, quotes in (
        ("c001.json", [expected[0]]),
        ("c002.json", [expected[1]]),
        ("validated.json", expected[::-1]),
    ):
        path = run_gateway_next(
            workspace, SETTINGS, httpx2.MockTransport(send), confirm=lambda _: True
        )
        assert path.name == name
        summary = json.loads(path.read_bytes())["summary"]
        assert summary["language"] == "zh-TW"
        assert summary["quotes"] == quotes
    notes = tmp_path / "notes"
    notes.mkdir()
    advance_episode(workspace, lambda _: pytest.fail(), export_dir=notes)
    note = next(notes.glob("*.md")).read_text()
    note = html.unescape(note.split("## 引文\n", 1)[1].split("\n## ", 1)[0])
    for source, translation in zip(sources, translations, strict=True):
        assert source in note
        assert f"AI 翻譯 · {translation}" in note


@pytest.mark.parametrize("case", ["duplicate", "other_chunk", "translated_quote", "multiple"])
def test_invalid_map_selections_require_review(tmp_path: Path, case: str) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    reply = json.loads(_reply(task, "c001"))
    item = reply["quotes"][0]
    if case == "duplicate":
        reply["quotes"].append(item)
    elif case == "other_chunk":
        item["segment_ids"] = ["segment-2"]
    elif case == "multiple":
        item["segment_ids"].append("segment-2")
    else:
        item["quote"] = "觀察氣溫。"
    with pytest.raises(SummaryError):
        run_gateway_next(
            workspace,
            SETTINGS,
            httpx2.MockTransport(lambda _: _response(json.dumps(reply))),
            confirm=lambda _: True,
        )
    _blocked(workspace, "review_map")
    assert not (task / "map-results/c001.json").exists()
    assert json.loads((task / "gateway-map-response-c001.json").read_bytes()) == reply


@pytest.mark.parametrize("invalid_stage", [None, "map", "reduce"])
def test_incremental_maps_and_reduce(tmp_path: Path, invalid_stage: str | None) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    calls: list[str] = []

    def send(post: httpx2.Request) -> httpx2.Response:
        prompt = json.loads(post.content)["messages"][1]["content"]
        assert "verbatim" not in prompt
        stage = "reduce" if "MAP SUMMARIES JSONL (DATA)" in prompt else "map"
        chunk = None
        if stage == "map":
            chunk = "c001" if "Excerpt 1." in prompt else "c002"
            assert not ("Excerpt 1." in prompt and "Excerpt 2." in prompt)
        calls.append(chunk or stage)
        return _response(_reply(task, chunk, invalid=stage == invalid_stage and chunk != "c002"))

    def run() -> Path:
        return run_gateway_next(
            workspace, SETTINGS, httpx2.MockTransport(send), confirm=lambda _: True
        )

    if invalid_stage == "map":
        with pytest.raises(SummaryError, match="Unknown or duplicate quote"):
            run()
        _blocked(workspace, "review_map")
        draft = tmp_path / "fixed.json"
        draft.write_text(_reply(task, "c001"))
        with episode_summary_target(workspace) as target:
            map_import(*target, "c001", draft)
    else:
        assert run().name == "c001.json"
    with episode_summary_target(workspace) as target:
        with pytest.raises(SummaryError, match="incomplete"):
            reduce_prepare(*target)
    assert run().name == "c002.json"
    if invalid_stage == "reduce":
        with pytest.raises(SummaryError, match="Unknown or duplicate quote"):
            run()
        _blocked(workspace, "review_reduce")
        assert not (task / "validated.json").exists()
    else:
        assert run() == task / "validated.json"
        saved = json.loads((task / "validated.json").read_bytes())
        assert saved["summary"]["quotes"][0]["quote"] == "Excerpt 1. 观察气温。" + "x" * 4100
        _blocked(workspace, "export")
    assert calls == ["c001", "c002", "reduce"]
    assert len(list((task / "gateway-usage").glob("*.json"))) == 3


@pytest.mark.parametrize("failure", ["timeout", "interrupt", "stale", "cancel"])
def test_failure_stops_before_another_send(tmp_path: Path, failure: str) -> None:
    workspace, task = _workspace(tmp_path)

    def confirm(approval: GatewayApproval) -> bool:
        if failure == "stale":
            source = workspace / "transcription/transcript.json"
            source.write_bytes(source.read_bytes() + b" ")
        return failure != "cancel"

    def send(post: httpx2.Request) -> httpx2.Response:
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "timeout":
            raise httpx2.ReadTimeout("synthetic timeout")
        pytest.fail("unapproved request")

    expected = {
        "timeout": GatewayError,
        "interrupt": KeyboardInterrupt,
        "cancel": GatewayError,
        "stale": SummaryError,
    }
    with pytest.raises(expected[failure]):
        run_gateway_next(workspace, SETTINGS, httpx2.MockTransport(send), confirm=confirm)
    if failure in ("cancel", "stale"):
        assert not (task / "gateway-usage").exists()
    else:
        receipt = task / "gateway-usage/direct.json"
        state = "started" if failure == "interrupt" else "delivery_unknown"
        assert json.loads(receipt.read_bytes())["state"] == state
        _blocked(workspace, "review_attempt")


def test_codex_attempt_blocks_gateway(tmp_path: Path) -> None:
    workspace, task = _workspace(tmp_path)
    UsageAttempt(task, "direct", None, "gpt-6-luna", "medium", "standard")
    _blocked(workspace, "review_attempt")


def test_corrupt_completed_map_history_blocks_next_map(tmp_path: Path) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    transport = httpx2.MockTransport(lambda _: _response(_reply(task, "c001")))
    run_gateway_next(workspace, SETTINGS, transport, confirm=lambda _: True)
    (task / "gateway-usage/c001.json").write_text("{}")
    _blocked(workspace, "review_attempt")


@pytest.mark.parametrize("failure", ["start", "reply", "finish"])
def test_storage_failure_preserves_dispatch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    workspace, task = _workspace(tmp_path)
    original = publish_new_file
    calls: list[str] = []

    def write(path: Path, data: bytes) -> None:
        if failure == "start" or failure == "finish" or path.parent == task:
            raise OSError("synthetic write error")
        original(path, data)

    monkeypatch.setattr(
        pipeline, "replace_local_file" if failure == "finish" else "publish_new_file", write
    )

    def send(post: httpx2.Request) -> httpx2.Response:
        calls.append(str(post.url))
        return _response(_reply(task))

    with pytest.raises(OSError, match="synthetic"):
        run_gateway_next(workspace, SETTINGS, httpx2.MockTransport(send), confirm=lambda _: True)
    assert not (task / "validated.json").exists()
    if failure == "start":
        assert not calls
        return
    assert len(calls) == 1
    _blocked(workspace, "review_direct" if failure == "finish" else "review_attempt")
    if failure == "finish":
        assert (task / "gateway-direct-response.json").read_text() == _reply(task)


def test_model_names_cannot_copy_gateway_key_into_receipts(tmp_path: Path) -> None:
    workspace, task = _workspace(tmp_path)
    leaked = "alias/" + SETTINGS.api_key
    with pytest.raises(GatewayError, match="settings"):
        run_gateway_next(
            workspace,
            replace(SETTINGS, model=leaked),
            httpx2.MockTransport(lambda _: pytest.fail()),
            confirm=lambda _: pytest.fail(),
        )
    assert not (task / "gateway-usage").exists()

    def send(post: httpx2.Request) -> httpx2.Response:
        payload = _response(_reply(task)).json()
        return httpx2.Response(200, json={**payload, "model": leaked})

    run_gateway_next(workspace, SETTINGS, httpx2.MockTransport(send), confirm=lambda _: True)
    receipt = (task / "gateway-usage/direct.json").read_text()
    assert json.loads(receipt)["reported_model"] is None
    assert SETTINGS.api_key not in receipt


@pytest.fixture
def gateway_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CliRunner:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_CLIPROXY_DIR", raising=False)
    for key, value in {
        "SUMMARY_PROVIDER": "gateway",
        "AI_BASE_URL": SETTINGS.base_url,
        "AI_API_KEY": SETTINGS.api_key,
        "AI_MODEL": SETTINGS.model,
        "AI_RESPONSE_FORMAT": "json_schema",
        "AI_TIMEOUT_SECONDS": "13",
        "AI_MAX_RETRIES": "0",
        "ALLOW_PAID_API": "false",
        "ALLOW_CLOUD_EXPORT": "true",
    }.items():
        monkeypatch.setenv(key, value)
    return CliRunner()


def test_cli_local_status_and_live_gate(gateway_cli: CliRunner) -> None:
    status = gateway_cli.invoke(app, ["gateway", "status"])
    assert status.exit_code == 0 and SETTINGS.model in status.output
    assert SETTINGS.api_key not in status.output
    for command in ("test", "models"):
        result = gateway_cli.invoke(app, ["gateway", command])
        assert result.exit_code == 1 and "verified Gateway" in result.output


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("AI_API_KEY", ""),
        ("AI_MAX_RETRIES", "1"),
        ("AI_TIMEOUT_SECONDS", "0"),
        ("AI_RESPONSE_FORMAT", "auto"),
        ("ALLOW_PAID_API", "true"),
        ("AI_BASE_URL", f"https://{SETTINGS.api_key}.example/v1"),
        ("AI_MODEL", SETTINGS.api_key),
        ("ALLOW_CLOUD_EXPORT", "yes"),
    ],
)
def test_cli_invalid_settings(gateway_cli: CliRunner, key: str, value: str) -> None:
    result = gateway_cli.invoke(app, ["gateway", "status"], env={key: value})
    assert result.exit_code == 1
    assert SETTINGS.api_key not in result.output


LOCAL_KEY = "a" * 64


@pytest.fixture
def local_cli(gateway_cli: CliRunner, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    monkeypatch.setenv("AI_MODEL", MODEL)
    monkeypatch.setenv("AI_BASE_URL", URL)
    monkeypatch.setenv("AI_API_KEY", LOCAL_KEY)
    return gateway_cli


def test_dotenv_gateway(
    tmp_path: Path, gateway_cli: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("AI_BASE_URL", "AI_MODEL", "AI_API_KEY", "ALLOW_CLOUD_EXPORT"):
        monkeypatch.delenv(key)
    path = tmp_path / ".env"
    key = "local-demo_key.${fixture}"
    values = f'AI_BASE_URL={URL}\nAI_MODEL={MODEL}\nAI_API_KEY="{key}"\n'
    path.write_text(values)
    report = gateway_cli.invoke(app, ["gateway", "status"])
    assert report.exit_code == 0 and key not in report.output
    with pytest.raises(GatewayError):
        provider_cli.preview_gateway()
    path.write_text(values + "ALLOW_CLOUD_EXPORT=true\nOPENAI_API_KEY=ignored\n")
    original = os.getenv("OPENAI_API_KEY")
    settings = provider_cli.preview_gateway().settings
    assert settings.api_key == key and "AI_API_KEY" not in os.environ
    assert os.getenv("OPENAI_API_KEY") == original
    monkeypatch.setenv("AI_API_KEY", "shell-precedence")
    assert provider_cli._settings().api_key == "shell-precedence"
    monkeypatch.delenv("AI_API_KEY")
    path.write_text(values.replace(key, "changed") + "ALLOW_CLOUD_EXPORT=true\n")
    with pytest.raises(GatewayError):
        settings.verify_route(transfer=True)
    path.write_text(values + "ALLOW_PAID_API=true\n")
    monkeypatch.delenv("ALLOW_PAID_API")
    assert gateway_cli.invoke(app, ["gateway", "status"]).exit_code == 1


def test_dotenv_refuses_symlink(tmp_path: Path, gateway_cli: CliRunner) -> None:
    (tmp_path / ".env").symlink_to(tmp_path / "secret")
    result = gateway_cli.invoke(app, ["gateway", "status"])
    assert result.exit_code == 1 and "Cannot read Gateway .env" in result.output


def test_local_route_restrictions(local_cli: CliRunner, tmp_path: Path) -> None:
    assert local_cli.invoke(app, ["gateway", "status"]).exit_code == 0
    for name, value in [
        ("AI_MODEL", "other"),
        ("AI_API_KEY", "illegal key"),
        ("AI_CLIPROXY_DIR", str(tmp_path)),
        ("AI_RESPONSE_FORMAT", "text"),
    ]:
        result = local_cli.invoke(app, ["gateway", "status"], env={name: value})
        assert result.exit_code == 1 and LOCAL_KEY not in result.output
    args = ["episode", "preview", "--gateway"]
    assert local_cli.invoke(app, args).exit_code == 1
    args.extend(["--import-dir", str(tmp_path)])
    assert local_cli.invoke(app, [*args, "--native"]).exit_code == 1
    assert local_cli.invoke(app, args, env={"ALLOW_CLOUD_EXPORT": "false"}).exit_code == 1


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AI_API_KEY", "b" * 64),
        ("AI_BASE_URL", "https://other.invalid/v1"),
        ("AI_MODEL", "different"),
        ("ALLOW_CLOUD_EXPORT", "false"),
        ("ALLOW_PAID_API", "true"),
        ("AI_MAX_RETRIES", "1"),
        ("AI_RESPONSE_FORMAT", "text"),
    ],
)
def test_external_config_change_blocks_dispatch(
    tmp_path: Path, local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    workspace, task = _workspace(tmp_path)
    settings = provider_cli.preview_gateway().settings

    def change_config(_: GatewayApproval) -> bool:
        monkeypatch.setenv(name, value)
        return True

    with pytest.raises(GatewayError, match="verified"):
        run_gateway_next(
            workspace,
            settings,
            httpx2.MockTransport(lambda _: pytest.fail()),
            confirm=change_config,
        )
    assert not (task / "gateway-usage").exists()


def test_local_preview_dispatch(
    tmp_path: Path, local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, task = _workspace(tmp_path)
    calls: list[str] = []

    def send(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return _response(_reply(task), MODEL)

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: httpx2.MockTransport(send))
    gateway = provider_cli.preview_gateway()
    assert gateway.live
    with episode_summary_target(workspace) as target:
        scope = gateway.preview(target, "direct", None)
        assert not calls
        gateway.send(target, lambda actual: actual == scope)
    assert calls == [URL + "/chat/completions"]
    assert (task / "validated.json").exists()


def test_local_model_mismatch_stops(tmp_path: Path, local_cli: CliRunner) -> None:
    workspace, task = _workspace(tmp_path)
    settings = provider_cli.preview_gateway().settings
    with pytest.raises(GatewayError, match="model missing or changed"):
        run_gateway_next(
            workspace,
            settings,
            httpx2.MockTransport(lambda _: _response(_reply(task))),
            confirm=lambda _: True,
        )
    assert not (task / "validated.json").exists()
    _blocked(workspace, "review_attempt")


@pytest.mark.parametrize("status", [200, 404, 302, 401])
def test_cli_diagnostics(
    local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    calls: list[str] = []

    def probe(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET" and not request.content
        assert request.headers["authorization"] == f"Bearer {LOCAL_KEY}"
        assert request.extensions["timeout"]["read"] == 13
        calls.append(str(request.url))
        return httpx2.Response(status, json={"data": [{"id": "other-secret"}, {"id": MODEL}]})

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: httpx2.MockTransport(probe))
    for command in ("test", "models"):
        result = local_cli.invoke(app, ["gateway", command])
        assert result.exit_code == (0 if status == 200 else 1), result.output
        assert (MODEL in result.output) == (command == "models" and status == 200)
        assert "other-secret" not in result.output and LOCAL_KEY not in result.output
        if status == 404:
            assert "listing unavailable" in result.output
    assert calls == [URL + "/models"] * 2


@pytest.mark.parametrize("multi", [False, True])
def test_cli_gateway_steps(
    tmp_path: Path, local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, multi: bool
) -> None:
    workspace, task = _workspace(tmp_path, multi=multi)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    calls: list[str] = []

    def send(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.method)
        chunk = f"c{len(calls):03}" if multi and len(calls) <= 2 else None
        return _response(_reply(task, chunk), MODEL)

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: httpx2.MockTransport(send))
    args = ["--workspace", str(workspace), "--model", MODEL]
    stages = ["map", "map", "reduce"] if multi else ["direct"]
    first = ["summary", "run-" + stages[0], *args]
    for command, env in [
        (["summary", "run-reduce", *args], {}),
        (first, {"ALLOW_CLOUD_EXPORT": "false"}),
        (first, {"AI_MODEL": "other"}),
        (first, {"SUMMARY_PROVIDER": "unknown"}),
        (first + ["--effort", "low"], {}),
    ]:
        assert local_cli.invoke(app, command, env=env, input="y\n").exit_code == 1
    cancelled = local_cli.invoke(app, first, input="n\n")
    assert cancelled.exit_code == 1 and "cancelled" in cancelled.output
    assert not calls and not (task / "gateway-usage").exists()
    for index, stage in enumerate(stages, 1):
        result = local_cli.invoke(app, ["summary", "run-" + stage, *args], input="y\n")
        assert result.exit_code == 0, (result.output, result.exception)
        assert LOCAL_KEY not in result.output and task.name in result.output
        assert MODEL in result.output and "sha256=" in result.output
        assert "Cloud transfer" in result.output
        assert {
            "direct": "entire raw transcript",
            "map": "chunk's raw transcript",
            "reduce": "map summaries and raw transcript evidence",
        }[stage] in result.output
        assert calls == ["POST"] * index
    assert (task / "validated.json").is_file()


def test_cli_override_and_codex_billing(tmp_path: Path, gateway_cli: CliRunner) -> None:
    workspace, _ = _workspace(tmp_path)
    args = ["summary", "run-direct", "--workspace", str(workspace), "--provider"]
    denied = gateway_cli.invoke(app, args + ["codex"])
    assert denied.exit_code == 1 and "--included-only" in denied.output
    offline = gateway_cli.invoke(app, args + ["manual"], env={"AI_BASE_URL": "invalid"})
    assert offline.exit_code == 0 and Path(json.loads(offline.output)["package"]).exists()


# G6 only. No caller-supplied transcripts or workspaces.
def _reading(index: int, multi: bool) -> str:
    site = ("East", "West")[index]
    title = f"Excerpt {index + 1}. The {site} station measured rainfall in millimetres."
    if not multi:
        return title + " Monday recorded 3 mm and Tuesday recorded 7 mm."
    return title + "".join(
        f" On day {day:03} the {site} station recorded {(day + index) % 10} mm of rain."
        for day in range(1, 91)
    )


def _compatibility(
    root: Path,
    settings: GatewaySettings,
    transport: httpx2.BaseTransport,
    confirm: Callable[[GatewayApproval], bool],
    *,
    multi: bool,
    upstream: str,
) -> None:
    workspace, task = _workspace(root, multi=multi, readings=True)
    steps: list[tuple[Stage, str | None]] = (
        [("map", "c001"), ("map", "c002"), ("reduce", None)] if multi else [("direct", None)]
    )

    def step(stage: Stage, chunk: str | None) -> None:
        approved: list[GatewayApproval] = []

        def authorize(request: GatewayApproval) -> bool:
            if approved or (request.stage, request.chunk) != (stage, chunk):
                return False
            if not confirm(request):
                return False
            approved.append(request)
            return True

        saved = run_gateway_next(
            workspace, settings, transport, confirm=authorize, expected_stage=stage
        )
        receipt = GatewayReceipt.model_validate_json(
            (task / "gateway-usage" / f"{chunk or stage}.json").read_bytes()
        )
        if (
            receipt.state != "response_received"
            or receipt.body_sha256 != approved[0].scope.body_sha256
        ):
            pytest.fail("Missing or inconsistent Gateway receipt")
        if receipt.reported_model is None:
            pytest.fail("Reported model unknown. Verify the route privately before continuing")
        if receipt.reported_model not in (settings.model, upstream):
            pytest.fail("Unexpected reported model. Stop and verify the upstream")
        result = json.loads(saved.read_bytes())
        expected = [chunk] if chunk else (["c001", "c002"] if multi else ["c001"])
        if not result["locations"] or result["summary"]["coverage"]["chunk_ids"] != expected:
            pytest.fail("Missing citations or incomplete coverage")
        print(f"Validated {chunk or stage}. Usage counts: {receipt.tokens or 'unknown'}")

    for stage, chunk in steps:
        step(stage, chunk)
    notes = root / "notes"
    notes.mkdir(mode=0o700)
    advance_episode(workspace, lambda _: pytest.fail("Unexpected ASR"), export_dir=notes)
    (note,) = notes.glob("*.md")
    if "[[#^" not in note.read_text():
        pytest.fail("Missing Markdown citation")


def _live_confirmation(service: str, version: str, upstream: str, request: GatewayApproval) -> bool:
    scope = request.scope
    print(f"Rainfall fixture v1 | {service} {version} | {scope.endpoint}")
    print(f"Alias {scope.model} | approved upstream {upstream} | {scope.response_format}")
    print(
        f"Task {request.task_id} | {request.stage} {request.chunk or ''} | {scope.size_bytes} bytes"
    )
    print(f"SHA-256 {scope.body_sha256}")
    print("Cloud transfer of synthetic text, metadata, prompt and schema. Reduce includes maps.")
    print("Confirm rights, egress, retention and logs. No paid use, retries, rotation or fallback.")
    challenge = f"approve {scope.body_sha256[:12]}"
    return input(f"Type '{challenge}' for this request only, or Enter to cancel: ") == challenge


def _live_route() -> tuple[str, str, str, GatewaySettings]:
    settings = provider_cli._settings()
    service = os.getenv("G6_SERVICE", "")
    version = os.getenv("G6_VERSION", "")
    upstream = os.getenv("G6_UPSTREAM", "")
    if (
        os.getenv("ALLOW_CLOUD_EXPORT") != "true"
        or service != "CLIProxyAPI"
        or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,199}", value)
            or settings.api_key in value
            for value in (service, version, upstream)
        )
    ):
        pytest.fail("Check G6_SERVICE, G6_VERSION, G6_UPSTREAM and ALLOW_CLOUD_EXPORT")
    return service, version, upstream, settings


@pytest.mark.live
@pytest.mark.parametrize("flow", ["direct", "map-reduce"])
def test_gateway_compatibility_live(
    tmp_path: Path, pytestconfig: pytest.Config, flow: Literal["direct", "map-reduce"]
) -> None:
    """Only this test may construct a real transport. Each request needs fresh TTY consent."""
    if not all(
        pytestconfig.getoption(flag)
        for flag in ("--run-live", "--cloud-consent", "--force-enable-socket")
    ) or not (sys.stdin.isatty() and sys.stdout.isatty()):
        pytest.fail("Require all live flags and a private interactive terminal with pytest -s")
    service, version, upstream, settings = _live_route()
    settings.verify_route(transfer=True)
    if version != "v8.1.31" or upstream != MODEL:
        pytest.fail("Unverified route")
    with httpx2.HTTPTransport(verify=True, trust_env=False, retries=0) as transport:
        _compatibility(
            tmp_path,
            settings,
            transport,
            lambda request: _live_confirmation(service, version, upstream, request),
            multi=flow == "map-reduce",
            upstream=upstream,
        )


@pytest.mark.parametrize("multi", [False, True])
def test_gateway_compatibility_offline(
    tmp_path: Path,
    gateway_cli: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    multi: bool,
) -> None:
    monkeypatch.setenv("G6_SERVICE", "CLIProxyAPI")
    monkeypatch.setenv("G6_VERSION", "synthetic")
    monkeypatch.setenv("G6_UPSTREAM", "resolved-model")
    name, version, upstream, settings = _live_route()
    requests: list[GatewayApproval] = []
    sends: list[str] = []

    def confirm(request: GatewayApproval) -> bool:
        requests.append(request)
        monkeypatch.setattr("builtins.input", lambda _: f"approve {request.scope.body_sha256[:12]}")
        return _live_confirmation(name, version, upstream, request)

    def dispatch(post: httpx2.Request) -> httpx2.Response:
        assert len(requests) == len(sends) + 1
        request = requests[-1]
        sends.append(request.chunk or request.stage)
        task = tmp_path / "episode" / "summary-tasks" / request.task_id
        return _response(_reply(task, request.chunk))

    _compatibility(
        tmp_path, settings, httpx2.MockTransport(dispatch), confirm, multi=multi, upstream=upstream
    )
    assert sends == (["c001", "c002", "reduce"] if multi else ["direct"])


@pytest.mark.parametrize("key", ["G6_SERVICE", "G6_VERSION", "G6_UPSTREAM", "ALLOW_CLOUD_EXPORT"])
def test_gateway_compatibility_refuses_missing_route(
    gateway_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    monkeypatch.setenv("G6_SERVICE", "CLIProxyAPI")
    monkeypatch.setenv("G6_VERSION", "synthetic")
    monkeypatch.setenv("G6_UPSTREAM", "resolved-model")
    monkeypatch.delenv(key)
    with pytest.raises(pytest.fail.Exception, match="Check G6_SERVICE"):
        _live_route()


def test_gateway_compatibility_refuses_stale_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "approve stale")
    with pytest.raises(GatewayError, match="cancelled"):
        _compatibility(
            tmp_path,
            SETTINGS,
            httpx2.MockTransport(lambda _: pytest.fail("unexpected send")),
            lambda request: _live_confirmation("CLIProxyAPI", "synthetic", "test/summary", request),
            multi=False,
            upstream="test/summary",
        )
    assert not list(tmp_path.rglob("gateway-usage"))


@pytest.mark.parametrize("reported", [None, "other"])
def test_compatibility_stops_before_next_map(tmp_path: Path, reported: str | None) -> None:
    calls = 0

    def dispatch(post: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        (task,) = (tmp_path / "episode" / "summary-tasks").iterdir()
        response = _response(_reply(task, "c001")).json()
        response["model"] = reported
        return httpx2.Response(200, json=response)

    with pytest.raises(pytest.fail.Exception, match="model"):
        _compatibility(
            tmp_path,
            SETTINGS,
            httpx2.MockTransport(dispatch),
            lambda _: True,
            multi=True,
            upstream="approved",
        )
    assert calls == 1


def test_gateway_progress_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    monkeypatch.setenv("AI_CLIPROXY_DIR", "invalid")

    def progress() -> dict[str, object]:
        result = CliRunner().invoke(app, ["gateway", "progress", "--workspace", str(workspace)])
        assert result.exit_code == 0
        assert "Excerpt" not in result.stdout and str(workspace) not in result.stdout
        return dict(json.loads(result.stdout))

    before = set(task.rglob("*"))
    assert progress()["remaining_requests"] == 3
    estimate = progress()["full_episode_estimate"]
    assert isinstance(estimate, dict) and estimate["requests"] == 3
    assert set(task.rglob("*")) == before
    for index, chunk in enumerate(("c001", "c002", None), 1):
        run_gateway_next(
            workspace,
            SETTINGS,
            httpx2.MockTransport(lambda _, chunk=chunk: _response(_reply(task, chunk))),
            confirm=lambda _: True,
        )
        status = progress()
        assert status["remaining_requests"] == 3 - index
        assert status["validated_maps"] == min(index, 2)
        counts = status["gateway_usage"]
        assert isinstance(counts, dict)
        assert isinstance(counts.pop("duration_ms"), int)
        assert counts == {
            "receipts": index,
            "prompt_tokens": 12 * index,
            "completion_tokens": 5 * index,
            "total_tokens": None,
            "cost": None,
        }
    assert progress()["next"] == "export"
    assert progress()["full_episode_estimate"] is None
    receipt = task / "gateway-usage" / "reduce.json"
    receipt.write_bytes(b"{}")
    assert progress()["gateway_usage"] is None


@pytest.mark.parametrize("multi", [False, True])
def test_episode_scope_success(tmp_path: Path, multi: bool) -> None:
    workspace, task = _workspace(tmp_path, multi=multi)
    approvals: list[EpisodeScope] = []
    chunks = ["c001", "c002", None] if multi else [None]
    calls: list[str | None] = []

    def approve(scope: EpisodeScope) -> bool:
        approvals.append(scope)
        assert SETTINGS.api_key not in repr(scope)
        assert scope.model == SETTINGS.model and scope.language == "en"
        assert [chunk for _, chunk in scope.steps] == chunks
        return True

    def send(_: httpx2.Request) -> httpx2.Response:
        chunk = chunks[len(calls)]
        calls.append(chunk)
        return _response(_reply(task, chunk), SETTINGS.model)

    transport = httpx2.MockTransport(send)
    run_episode(workspace, SETTINGS, transport, confirm_simulation=approve)
    with pytest.raises(SummaryError, match="export"):
        run_episode(workspace, SETTINGS, transport, confirm_simulation=approve)
    assert len(approvals) == 1 and calls == chunks
    assert (task / "validated.json").exists()


def test_episode_scope_pause_and_resume(tmp_path: Path) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    calls: list[str | None] = []
    approvals: list[EpisodeScope] = []

    def approve(scope: EpisodeScope) -> bool:
        approvals.append(scope)
        return True

    def pause(stage: Stage, chunk: str | None) -> None:
        assert (stage, chunk) == ("map", "c001")
        raise KeyboardInterrupt

    def send(_: httpx2.Request) -> httpx2.Response:
        chunk = ("c001", "c002", None)[len(calls)]
        calls.append(chunk)
        return _response(_reply(task, chunk), SETTINGS.model)

    transport = httpx2.MockTransport(send)
    with pytest.raises(KeyboardInterrupt):
        run_episode(workspace, SETTINGS, transport, confirm_simulation=approve, on_validated=pause)
    assert calls == ["c001"]
    run_episode(workspace, SETTINGS, transport, confirm_simulation=approve)
    assert len(approvals) == 2 and approvals[1].steps == (("map", "c002"), ("reduce", None))
    assert calls == ["c001", "c002", None]


def test_episode_scope_rejects_changed_map(tmp_path: Path) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    calls: list[str] = []

    def send(_: httpx2.Request) -> httpx2.Response:
        calls.append("map")
        return _response(_reply(task, "c001"), SETTINGS.model)

    def mutate(stage: Stage, chunk: str | None) -> None:
        path = task / "map-results" / "c001.json"
        path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(SummaryError, match="scope changed"):
        run_episode(
            workspace,
            SETTINGS,
            httpx2.MockTransport(send),
            confirm_simulation=lambda _: True,
            on_validated=mutate,
        )
    assert calls == ["map"]


def test_episode_scope_rejects_live_and_cancel(tmp_path: Path, local_cli: CliRunner) -> None:
    workspace, task = _workspace(tmp_path)
    transport = httpx2.MockTransport(lambda _: pytest.fail())
    with pytest.raises(GatewayError, match="offline simulation"):
        run_episode(
            workspace,
            provider_cli.preview_gateway().settings,
            transport,
            confirm_simulation=lambda _: pytest.fail(),
        )
    with pytest.raises(GatewayError, match="offline simulation"):
        run_episode(
            workspace, SETTINGS, httpx2.BaseTransport(), confirm_simulation=lambda _: pytest.fail()
        )
    with pytest.raises(GatewayError, match="cancelled"):
        run_episode(workspace, SETTINGS, transport, confirm_simulation=lambda _: False)
    assert not (task / "gateway-usage").exists()


def test_episode_scope_uncertain_delivery(tmp_path: Path) -> None:
    workspace, _ = _workspace(tmp_path, multi=True)
    calls: list[str] = []

    def send(_: httpx2.Request) -> httpx2.Response:
        calls.append("attempt")
        raise httpx2.ReadTimeout("synthetic")

    transport = httpx2.MockTransport(send)
    with pytest.raises(GatewayError, match="unknown"):
        run_episode(workspace, SETTINGS, transport, confirm_simulation=lambda _: True)
    with pytest.raises(SummaryError, match="review_attempt"):
        run_episode(workspace, SETTINGS, transport, confirm_simulation=lambda _: pytest.fail())
    assert calls == ["attempt"]


def test_episode_scope_redacts_destination_before_approval(tmp_path: Path) -> None:
    workspace, task = _workspace(tmp_path)
    settings = replace(SETTINGS, base_url=f"https://{SETTINGS.api_key}.example/v1")
    with pytest.raises(GatewayError, match="Invalid Gateway destination") as error:
        run_episode(
            workspace,
            settings,
            httpx2.MockTransport(lambda _: pytest.fail()),
            confirm_simulation=lambda _: pytest.fail(),
        )
    assert SETTINGS.api_key not in str(error.value)
    assert not (task / "gateway-usage").exists()


@pytest.mark.parametrize("multi", [False, True])
def test_episode_run_cli(
    tmp_path: Path, local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, multi: bool
) -> None:
    workspace, task = _workspace(tmp_path, multi=multi)
    args = ["gateway", "run-episode", "--workspace", str(workspace)]
    calls: list[str | None] = []
    chunks = ["c001", "c002", None] if multi else [None]

    def send(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST" and str(request.url) == URL + "/chat/completions"
        chunk = chunks[len(calls)]
        calls.append(chunk)
        return _response(_reply(task, chunk), MODEL)

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: httpx2.MockTransport(send))
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: False)
    assert local_cli.invoke(app, args, input="y\n").exit_code == 1
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    denied = local_cli.invoke(app, args, input="y\n", env={"ALLOW_CLOUD_EXPORT": "false"})
    assert denied.exit_code == 1 and not calls
    paused = local_cli.invoke(app, args, input="y\nn\n" if multi else "n\n")
    assert paused.exit_code == 1 and "cancelled" in paused.output
    assert calls == (["c001"] if multi else [])
    remaining = len(chunks) - len(calls)
    result = local_cli.invoke(app, args, input="y\n" * remaining)
    assert result.exit_code == 0, result.output
    assert result.output.count("Cloud transfer") == remaining
    assert result.output.count("Validated ") == remaining
    assert '"remaining_requests": 0' in result.output
    assert f'"prompt_tokens": {12 * len(chunks)}' in result.output
    assert LOCAL_KEY not in result.output and "Excerpt" not in result.output
    done = local_cli.invoke(app, args, env={"ALLOW_CLOUD_EXPORT": "false"})
    assert done.exit_code == 0 and "Already validated" in done.output
    assert calls == chunks


@pytest.mark.parametrize("failure", ["timeout", "invalid", "key"])
def test_episode_run_stops(
    tmp_path: Path, local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    workspace, task = _workspace(tmp_path, multi=True)
    args = ["gateway", "run-episode", "--workspace", str(workspace)]
    calls: list[str] = []

    def send(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.method)
        if failure == "timeout":
            raise httpx2.ReadTimeout("synthetic")
        if failure == "key":
            monkeypatch.setenv("AI_API_KEY", "b" * 64)
        return _response(_reply(task, "c001", invalid=failure == "invalid"), MODEL)

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: httpx2.MockTransport(send))
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    result = local_cli.invoke(app, args, input="y\ny\ny\n")
    assert result.exit_code == 1 and calls == ["POST"]
    assert not (task / "validated.json").exists()
    if failure != "key":
        blocked = local_cli.invoke(app, args, input="y\n")
        assert blocked.exit_code == 1 and "review_" in blocked.output
        assert calls == ["POST"]


def _rainfall_episode(
    root: Path,
    settings: GatewaySettings,
    transport: httpx2.BaseTransport,
    confirm: Callable[[str], bool],
) -> None:
    """D4 only. No external workspace or user-supplied transcript."""
    workspace, task = _workspace(root, multi=True, readings=True)
    steps = [("map", "c001"), ("map", "c002"), ("reduce", None)]
    approved: list[GatewayApproval] = []

    def permit(request: GatewayApproval) -> bool:
        if (
            request.task_id != task.name
            or len(approved) >= len(steps)
            or steps[len(approved)] != (request.stage, request.chunk)
            or request.scope.model != MODEL
            or request.scope.endpoint != URL + "/chat/completions"
            or request.scope.response_format != "json_schema"
        ):
            return False
        if not approved and not confirm(task.name):
            return False
        approved.append(request)
        return True

    def validated(stage: Stage, chunk: str | None) -> None:
        receipt = GatewayReceipt.model_validate_json(
            (task / "gateway-usage" / f"{chunk or stage}.json").read_bytes()
        )
        assert receipt.state == "response_received" and receipt.reported_model == MODEL
        assert receipt.body_sha256 == approved[-1].scope.body_sha256
        saved = task / "map-results" / f"{chunk}.json" if chunk else task / "validated.json"
        result = json.loads(saved.read_bytes())
        assert result["locations"]
        assert result["summary"]["coverage"]["chunk_ids"] == (
            [chunk] if chunk else ["c001", "c002"]
        )
        print(f"Validated {chunk or stage}. Tokens {receipt.tokens}", flush=True)

    run_episode(workspace, settings, transport, confirm_step=permit, on_validated=validated)
    assert len(approved) == 3
    notes = root / "notes"
    notes.mkdir(mode=0o700)
    advance_episode(workspace, lambda _: pytest.fail("Unexpected ASR"), export_dir=notes)
    (note,) = notes.glob("*.md")
    assert "[[#^" in note.read_text()


@pytest.mark.parametrize("allow", [True, False])
def test_episode_run_fixture(tmp_path: Path, local_cli: CliRunner, allow: bool) -> None:
    settings = provider_cli.preview_gateway().settings
    calls: list[str | None] = []
    approvals: list[str] = []

    def confirm(task: str) -> bool:
        approvals.append(task)
        return allow

    def send(_: httpx2.Request) -> httpx2.Response:
        chunk = ("c001", "c002", None)[len(calls)]
        calls.append(chunk)
        task = tmp_path / "episode" / "summary-tasks" / approvals[0]
        return _response(_reply(task, chunk), MODEL)

    transport = httpx2.MockTransport(send)
    if allow:
        _rainfall_episode(tmp_path, settings, transport, confirm)
        assert calls == ["c001", "c002", None]
    else:
        with pytest.raises(GatewayError, match="cancelled"):
            _rainfall_episode(tmp_path, settings, transport, confirm)
        assert not calls
    assert len(approvals) == 1


@pytest.mark.live
def test_d4_rainfall_live(tmp_path: Path, pytestconfig: pytest.Config) -> None:
    if not all(
        pytestconfig.getoption(flag)
        for flag in ("--run-live", "--cloud-consent", "--force-enable-socket")
    ) or not (sys.stdin.isatty() and sys.stdout.isatty()):
        pytest.fail("Require all live flags and private interactive terminal")
    settings = provider_cli._summary_settings()

    def confirm(task: str) -> bool:
        print(f"D4 rainfall v1 | {task} | CLIProxyAPI v8.1.31 | {settings.endpoint()}")
        print(f"OpenAI Codex {MODEL} json_schema | Map c001, Map c002, Reduce once each.")
        print("Two synthetic 90-day readings, metadata, prompt, schema, summaries and evidence.")
        print("Verify rights, privacy, account, no paid use, no retries, rotation or fallback.")
        challenge = f"approve three {task[-12:]}"
        return input(f"Type '{challenge}' for these three requests or Enter to stop: ") == challenge

    with settings.live_transport() as transport:
        _rainfall_episode(tmp_path, settings, transport, confirm)


def test_episode_run_fixture_changed_before_consent(tmp_path: Path, local_cli: CliRunner) -> None:
    def change(task: str) -> bool:
        manifest = tmp_path / "episode" / "summary-tasks" / task / "manifest.json"
        raw = json.loads(manifest.read_bytes())
        raw["language"] = "zh-TW"
        manifest.write_text(json.dumps(raw))
        return True

    with pytest.raises(SummaryError, match="scope changed"):
        _rainfall_episode(
            tmp_path,
            provider_cli.preview_gateway().settings,
            httpx2.MockTransport(lambda _: pytest.fail()),
            change,
        )


def test_episode_run_cli_single_consent(
    tmp_path: Path, local_cli: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal

    workspace, task = _workspace(tmp_path, multi=True)
    args = ["gateway", "run-episode", "--workspace", str(workspace), "--approve-episode"]
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)
    calls: list[str | None] = []

    def send(_: httpx2.Request) -> httpx2.Response:
        chunk = ("c001", "c002", None)[len(calls)]
        calls.append(chunk)
        if len(calls) == 1:
            signal.raise_signal(signal.SIGINT)
        return _response(_reply(task, chunk), MODEL)

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: httpx2.MockTransport(send))
    before = signal.getsignal(signal.SIGINT)
    assert local_cli.invoke(app, args, input="n\n").exit_code == 1 and not calls
    paused = local_cli.invoke(app, args, input="y\n")
    assert paused.exit_code == 0 and calls == ["c001"]
    assert "c001, c002, reduce" in paused.output and "Stop requested" in paused.output
    assert signal.getsignal(signal.SIGINT) == before
    resumed = local_cli.invoke(app, args, input="y\n")
    assert resumed.exit_code == 0 and "Remaining requests (2): c002, reduce" in resumed.output
    assert calls == ["c001", "c002", None]
    assert (task / "validated.json").exists()


@pytest.mark.live
def test_d5_rainfall_live(tmp_path: Path, pytestconfig: pytest.Config) -> None:
    """Verify the production episode grant on a new synthetic workspace only."""
    if not all(
        pytestconfig.getoption(flag)
        for flag in ("--run-live", "--cloud-consent", "--force-enable-socket")
    ) or not (sys.stdin.isatty() and sys.stdout.isatty()):
        pytest.fail("Require live flags and a private terminal")
    settings = provider_cli._summary_settings()
    workspace, task = _workspace(tmp_path, multi=True, readings=True)

    def approve(scope: EpisodeScope) -> bool:
        if (
            scope.task_id != task.name
            or scope.steps != (("map", "c001"), ("map", "c002"), ("reduce", None))
            or scope.completed
        ):
            return False
        print(
            f"D5 rainfall v1 | CLIProxyAPI v8.1.31 | {scope.endpoint} | "
            f"OpenAI Codex {scope.model} json_schema"
        )
        print(
            "Two synthetic 90-day maps and Reduce once each. "
            "Metadata, prompts, schemas, summaries and evidence."
        )
        print("Verify account, rights and privacy. No paid use, retries, rotation or fallback.")
        challenge = f"approve three {task.name[-12:]}"
        return input(f"Type '{challenge}' or Enter to stop: ") == challenge

    def check(stage: Stage, chunk: str | None) -> None:
        receipt = GatewayReceipt.model_validate_json(
            (task / "gateway-usage" / f"{chunk or stage}.json").read_bytes()
        )
        assert receipt.state == "response_received" and receipt.reported_model == MODEL
        saved = task / "map-results" / f"{chunk}.json" if chunk else task / "validated.json"
        assert json.loads(saved.read_bytes())["locations"]
        print(f"Validated {chunk or stage}. Tokens {receipt.tokens}", flush=True)

    with settings.live_transport() as transport:
        run_episode(workspace, settings, transport, confirm_episode=approve, on_validated=check)
    assert (task / "validated.json").is_file()


@pytest.mark.parametrize("multi", [False, True])
def test_paid_openai_steps(
    tmp_path: Path, gateway_cli: CliRunner, monkeypatch: pytest.MonkeyPatch, multi: bool
) -> None:
    workspace, task = _workspace(tmp_path, multi=multi)
    key = "sk-" + "x" * 32
    for var in ("AI_BASE_URL", "AI_MODEL", "AI_API_KEY", "AI_RESPONSE_FORMAT", "OPENAI_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", key)
    monkeypatch.setenv("ALLOW_PAID_API", "true")
    calls: list[int] = []

    def send(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {key}"
        payload = json.loads(request.content)
        assert payload["store"] is False and payload["max_completion_tokens"] == 16384
        assert payload["model"] == MODEL and payload["response_format"]["type"] == "json_schema"
        calls.append(len(request.content))
        chunk = f"c{len(calls):03}" if multi and len(calls) <= 2 else None
        return _response(_reply(task, chunk), MODEL)

    def transport(**kwargs: object) -> httpx2.MockTransport:
        assert kwargs == {"verify": True, "trust_env": False, "retries": 0}
        return httpx2.MockTransport(send)

    args = ["gateway", "run-openai", "--workspace", str(workspace), "--task-token-budget"]
    command = [*args, "500000"]
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: False)
    assert gateway_cli.invoke(app, command, input="PAY\n").exit_code == 1
    monkeypatch.setattr(summary_cli, "_interactive_terminal", lambda: True)

    class BlockedTransport(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            pytest.fail("Unqualified workspace reached the network")

    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_: BlockedTransport())
    preview = gateway_cli.invoke(app, command, input="PAY\n")
    assert preview.exit_code == 1 and "awaits qualification" in preview.output
    monkeypatch.setattr(httpx2, "HTTPTransport", transport)
    for var, value in [
        ("ALLOW_PAID_API", "false"),
        ("ALLOW_CLOUD_EXPORT", "false"),
        ("AI_MAX_RETRIES", "1"),
        ("OPENAI_API_KEY", ""),
        ("AI_BASE_URL", "https://wrong.invalid/v1"),
        ("AI_CLIPROXY_DIR", "x"),
        ("OPENAI_BASE_URL", "https://wrong.invalid/v1"),
    ]:
        result = gateway_cli.invoke(app, command, env={var: value}, input="PAY\n")
        assert result.exit_code == 1 and key not in result.output
    for answer in ("y", "cancel", ""):
        assert gateway_cli.invoke(app, command, input=answer + "\n").exit_code == 1
    assert gateway_cli.invoke(app, [*args, "1"], input="PAY\n").exit_code == 1
    assert calls == [] and not (task / "gateway-usage").exists()
    for index, step in enumerate(["c001", "c002", "reduce"] if multi else ["direct"], 1):
        result = gateway_cli.invoke(app, command, input="PAY\n")
        assert result.exit_code == 0, result.output
        assert (
            len(calls) == index and "PAID OpenAI API" in result.output and key not in result.output
        )
        raw = (task / "gateway-usage" / f"{step}.json").read_text()
        assert key not in raw
        reserved = json.loads(raw)["openai_reserved_tokens"]
        assert reserved == calls[-1] + 4096 + 16384
        if step == "c001":
            blocked = gateway_cli.invoke(app, [*args, str(reserved + 1)], input="PAY\n")
            assert (
                blocked.exit_code == 1 and "budget exceeded" in blocked.output and len(calls) == 1
            )
    assert (task / "validated.json").is_file()
    assert gateway_cli.invoke(app, command, input="PAY\n").exit_code == 1
    assert len(calls) == (3 if multi else 1)


@pytest.mark.live
@pytest.mark.parametrize("multi", [False, True], ids=["direct", "map-reduce"])
def test_openai_synthetic_live(tmp_path: Path, pytestconfig: pytest.Config, multi: bool) -> None:
    if (
        not all(
            pytestconfig.getoption(flag)
            for flag in ("--run-live", "--cloud-consent", "--force-enable-socket")
        )
        or not summary_cli._interactive_terminal()
    ):
        pytest.fail("Require all live flags and an interactive terminal")
    if os.getenv("AUTOPODCAST_PAID_FIXTURE") != "rainfall-v1":
        pytest.fail("Require separate authorization of the paid synthetic rainfall fixture")
    workspace, task = _workspace(tmp_path, multi=multi, readings=True)
    for step in ["c001", "c002", "reduce"] if multi else ["direct"]:
        print("Synthetic rainfall v1. Verify separate paid approval for", step)
        provider_cli._run_openai(workspace, 500000, synthetic=True)
        receipt = GatewayReceipt.model_validate_json(
            (task / "gateway-usage" / f"{step}.json").read_bytes()
        )
        assert receipt.reported_model == MODEL and receipt.state == "response_received"
        assert receipt.openai_reserved_tokens and receipt.tokens
    assert json.loads((task / "validated.json").read_bytes())["locations"]


@pytest.mark.parametrize("total", [1, None, 60])
def test_openai_reservations_include_partial_usage(tmp_path: Path, total: int | None) -> None:
    from autopodcast.providers.gateway_usage import GatewayUsage, openai_reserved

    directory = tmp_path / "gateway-usage"
    directory.mkdir()
    receipt = GatewayReceipt(
        task_id=tmp_path.name,
        stage="map",
        chunk="c001",
        requested_model=MODEL,
        response_format="json_schema",
        body_sha256="0" * 64,
        openai_reserved_tokens=10,
        tokens=GatewayUsage(prompt_tokens=17, completion_tokens=8, total_tokens=total),
    )
    (directory / receipt.filename).write_bytes(receipt.encoded())
    assert openai_reserved(tmp_path) == max(25, total or 0)
