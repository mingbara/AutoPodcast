"""React assets are opt-in and share the existing private HTTP boundary."""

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
@pytest.mark.parametrize("react_ui", [True, False])
def test_react_routes_are_exact_and_disabled_by_default(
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
