"""Loopback-only design preview for explicitly selected local workspaces."""

import json
import re
import secrets
import socket
from collections.abc import Callable
from contextlib import ExitStack
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from threading import BoundedSemaphore
from typing import BinaryIO

from autopodcast.episodes.episode import EpisodeError
from autopodcast.episodes.episode_preview import open_episode_preview
from autopodcast.media.ingestion import IngestionError
from autopodcast.storage.json_input import JSONInputError
from autopodcast.summaries.summary import SummaryError

_ERRORS = (EpisodeError, IngestionError, JSONInputError, SummaryError, OSError)
_ASSETS = {
    "": ("index.html", "text/html; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
    **{
        name: (name, "text/javascript; charset=utf-8")
        for name in ("app.js", "player.js", "summary.js", "transcript.js", "view.js")
    },
}


def _media_type(audio: BinaryIO) -> str | None:
    header = audio.read(12)
    if header.startswith(b"RIFF") and header[8:12] == b"WAVE":
        return "audio/wav"
    if header.startswith(b"ID3") and len(header) >= 10 and all(n < 128 for n in header[6:10]):
        a, b, c, d = header[6:10]
        footer = 10 if header[3] == 4 and header[5] & 16 else 0
        audio.seek(10 + footer + (a << 21 | b << 14 | c << 7 | d))
        header = audio.read(4)
    if (
        len(header) >= 4
        and header[0] == 255
        and header[1] & 224 == 224
        and header[1] & 24 != 8  # MPEG version is not reserved.
        and header[1] & 6 == 2  # Layer III, not ADTS AAC.
        and header[2] >> 4 not in (0, 15)
        and header[2] & 12 != 12
    ):
        return "audio/mpeg"
    return None


def _fingerprint(path: Path) -> tuple[int, int]:
    info = path.lstat()
    return info.st_dev, info.st_ino


def _range(value: str, size: int) -> tuple[int, int] | None:
    match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", value)
    if match is None:
        return None
    first, last = match.groups()
    if not first:
        return (max(0, size - int(last)), size - 1) if last and int(last) else None
    start, end = int(first), min(size - 1, int(last)) if last else size - 1
    return (start, end) if start <= end else None


class PreviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, workspaces: list[Path], port: int) -> None:
        if not 1 <= len(workspaces) <= 12:
            raise EpisodeError("Select between 1 and 12 completed workspaces")
        self.workspaces = tuple(path.absolute() for path in workspaces)
        self.prefix = f"/{secrets.token_urlsafe(24)}/"
        self.slots = BoundedSemaphore(12)
        self.catalog = []
        self.identity: list[tuple[tuple[int, int], str]] = []
        for index, path in enumerate(self.workspaces):
            expected = _fingerprint(path)
            with open_episode_preview(path, expected_directory=expected) as (preview, audio):
                if _media_type(audio) is None:
                    raise EpisodeError("The design preview currently supports WAV and MP3 only")
                self.identity.append((expected, preview.episode_id))
                self.catalog.append({"id": index, **preview.labels.model_dump()})
        super().__init__(("127.0.0.1", port), _Handler)

    @property
    def authority(self) -> str:
        return f"127.0.0.1:{self.server_port}"

    @property
    def url(self) -> str:
        return f"http://{self.authority}{self.prefix}"

    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            if isinstance(request, socket.socket):
                request.settimeout(10)
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: object, client_address: object) -> None:
        # Broken media connections and private request paths are not console logs.
        pass


class _Handler(BaseHTTPRequestHandler):
    server: PreviewServer

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _headers(self, status: HTTPStatus, kind: str, size: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "media-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def _body(self, content: bytes, kind: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._headers(status, kind, len(content))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _error(self, code: HTTPStatus) -> None:
        self._body(code.phrase.encode(), "text/plain; charset=utf-8", code)

    def _audio(self, audio: BinaryIO, size: int) -> None:
        raw_range = self.headers.get("Range")
        offsets = _range(raw_range, size) if raw_range is not None else (0, size - 1)
        if offsets is None:
            self._headers(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, "text/plain", 0)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        start, end = offsets
        kind = _media_type(audio)
        if kind is None:
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        audio.seek(start)
        left = end - start + 1
        self._headers(
            HTTPStatus.PARTIAL_CONTENT if raw_range is not None else HTTPStatus.OK, kind, left
        )
        self.send_header("Accept-Ranges", "bytes")
        if raw_range is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        while left:
            data = audio.read(min(left, 64 * 1024))
            if not data:
                return
            self.wfile.write(data)
            left -= len(data)

    def do_GET(self) -> None:
        if self.headers.get_all("Host") != [self.server.authority] or not self.path.startswith(
            self.server.prefix
        ):
            self._error(HTTPStatus.NOT_FOUND)
            return
        route = self.path[len(self.server.prefix) :]
        if route in _ASSETS:
            name, kind = _ASSETS[route]
            self._body(files("autopodcast").joinpath("preview_assets", name).read_bytes(), kind)
            return
        if route == "episodes.json":
            self._body(json.dumps(self.server.catalog).encode(), "application/json")
            return
        match = re.fullmatch(r"episode/([0-9]{1,2})/(data|audio)", route)
        if match is None or int(match[1]) >= len(self.server.workspaces):
            self._error(HTTPStatus.NOT_FOUND)
            return
        # Only a numeric slot into explicitly selected workspaces crosses HTTP.
        self._open(int(match[1]), match[2])

    do_HEAD = do_GET

    def _open(self, index: int, kind: str) -> None:
        # Keep failures before headers separate from mid-stream disconnects.
        workspace = self.server.workspaces[index]
        expected, episode_id = self.server.identity[index]
        with ExitStack() as stack:
            try:
                preview, audio = stack.enter_context(
                    open_episode_preview(workspace, expected_directory=expected)
                )
                if preview.episode_id != episode_id:
                    raise EpisodeError("Selected episode changed")
            except _ERRORS:
                self._error(HTTPStatus.CONFLICT)
                return
            if kind == "data":
                self._body(preview.model_dump_json().encode(), "application/json")
            else:
                self._audio(audio, preview.audio.size_bytes)


def serve_preview(workspaces: list[Path], port: int, ready: Callable[[str], None]) -> None:
    with PreviewServer(workspaces, port) as server:
        ready(server.url)
        server.serve_forever()
