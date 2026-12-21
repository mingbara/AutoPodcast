"""Preview entry selection and the shared private HTTP boundary."""

from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

import pytest
from typer.testing import CliRunner

from autopodcast import preview_server
from autopodcast.cli import app


def test_unbuilt_react_preview_explains_startup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preview_server, "files", lambda _: tmp_path)
    result = CliRunner().invoke(
        app, ["episode", "preview", "--import-dir", str(tmp_path), "--react"]
    )
    assert result.exit_code == 1
    assert "React assets are missing" in result.stderr
    assert "Open http" not in result.output


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(
    ("flags", "bundle", "expected"),
    [
        ([], "complete", "react"),
        ([], "absent", "native"),
        ([], "partial", "native"),
        ([], "empty", "native"),
        (["--native"], "complete", "native"),
        (["--react"], "complete", "react"),
        (["--react"], "partial", "missing"),
        (["--react"], "empty", "missing"),
        (["--react", "--native"], "complete", "conflict"),
    ],
)
def test_cli_selects_preview_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], bundle: str, expected: str
) -> None:
    root = tmp_path / "react_assets"
    if bundle != "absent":
        (root / "assets").mkdir(parents=True)
        (root / "index.html").write_bytes(b"html")
        (root / "assets/index.js").write_bytes(b"js")
        if bundle != "partial":
            (root / "assets/index.css").write_bytes(b"" if bundle == "empty" else b"css")
    monkeypatch.setattr(preview_server, "files", lambda _: tmp_path)
    starts: list[bool] = []

    def capture(server: preview_server.PreviewServer) -> None:
        starts.append(bool(server.react_assets))

    monkeypatch.setattr(preview_server.PreviewServer, "serve_forever", capture)
    result = CliRunner().invoke(
        app, ["episode", "preview", "--port", "0", "--import-dir", str(tmp_path), *flags]
    )
    if expected in {"missing", "conflict"}:
        assert result.exit_code == 1 and not starts and "Open http" not in result.output
        assert (
            "Choose either" if expected == "conflict" else "React assets are missing"
        ) in result.stderr
    else:
        assert result.exit_code == 0, result.output
        assert starts == [expected == "react"]
        assert ("/react/" in result.stdout) == (expected == "react")


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("react_ui", [True, False])
def test_explicit_preview_modes_keep_exact_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, react_ui: bool
) -> None:
    resources = tmp_path / "package"
    bundle = resources / "react_assets"
    native = resources / "preview_assets"
    native.mkdir(parents=True)
    (native / "index.html").write_bytes(b"native")
    (bundle / "assets").mkdir(parents=True)
    for name in ("index.html", "assets/index.js", "assets/index.css", "assets/unlisted.js"):
        (bundle / name).write_bytes(name.encode())
    monkeypatch.setattr(preview_server, "files", lambda _: resources)
    with preview_server.PreviewServer([], 0, import_dir=tmp_path, react_ui=react_ui) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()

        def get(path: str, *, host: str | None = None) -> tuple[int, dict[str, str], bytes]:
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("GET", path, headers={"Host": host} if host else {})
                response = conn.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                conn.close()

        try:
            assert server.url.endswith("/react/") is react_ui
            assert get(server.prefix)[2] == b"native"
            assert get(server.prefix + "episodes.json")[2] == b"[]"
            for suffix, content_type in (
                ("", "text/html"),
                ("assets/index.js", "text/javascript"),
                ("assets/index.css", "text/css"),
            ):
                status, headers, body = get(server.prefix + "react/" + suffix)
                assert status == (200 if react_ui else 404)
                if react_ui:
                    assert body == (suffix or "index.html").encode()
                    assert headers["Content-Type"].startswith(content_type)
                    assert headers["Cache-Control"] == "no-store"
                    assert headers["Referrer-Policy"] == "no-referrer"
                    assert "script-src 'self'" in headers["Content-Security-Policy"]
            assert get("/react/")[0] == 404
            assert get(server.prefix + "react/", host="other.example")[0] == 404
            for invalid in ("assets/unlisted.js", "../app.js", "assets/index.js?other=1"):
                assert get(server.prefix + "react/" + invalid)[0] == 404
        finally:
            server.shutdown()
            worker.join(timeout=5)
