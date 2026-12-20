"""Loopback-only design preview for explicitly selected local workspaces."""

import json
import re
import secrets
import socket
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from io import BufferedReader
from pathlib import Path
from threading import BoundedSemaphore, Condition
from time import monotonic
from typing import TYPE_CHECKING, BinaryIO, Literal, cast

from pydantic import RootModel

from autopodcast.codex.codex_provider import Runner
from autopodcast.episodes.episode import BackendFactory, EpisodeError
from autopodcast.episodes.episode_preview import _open_locked_preview, open_episode_preview
from autopodcast.media.ingestion import IngestionError
from autopodcast.preview_import import (
    IMPORT_NAME,
    IMPORT_READ_SECONDS,
    MAX_IMPORT_BYTES,
    ImportFailure,
    ImportInbox,
    decode_title,
)
from autopodcast.preview_jobs import PreviewJobs
from autopodcast.preview_recovery import REPLY_LIMIT, PreviewRecovery
from autopodcast.preview_summary import (
    GatewayConsent,
    GatewayOptions,
    PreviewSummaries,
    StopEpisode,
    SummaryConsent,
    SummaryOptions,
)
from autopodcast.providers.base import ProviderError
from autopodcast.storage.json_input import JSONInputError, parse_json
from autopodcast.summaries.summary import SummaryError

if TYPE_CHECKING:
    from autopodcast.episodes.gateway_summary import PreviewGateway

_ERRORS = (EpisodeError, IngestionError, JSONInputError, SummaryError, OSError)
_ASSETS = {
    "": ("index.html", "text/html; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
    **{
        name: (name, "text/javascript; charset=utf-8")
        for name in (
            "app.js",
            "jobs.js",
            "player.js",
            "summary.js",
            "summary_actions.js",
            "summary_recovery.js",
            "transcript.js",
            "upload.js",
            "view.js",
        )
    },
}

_REACT_ASSETS = {
    "react/": ("index.html", "text/html; charset=utf-8"),
    "react/assets/index.js": ("assets/index.js", "text/javascript; charset=utf-8"),
    "react/assets/index.css": ("assets/index.css", "text/css; charset=utf-8"),
}


def _react_bundle(*, required: bool) -> dict[str, tuple[bytes, str]]:
    root = files("autopodcast").joinpath("react_assets")
    try:
        assets = {
            route: (root.joinpath(*name.split("/")).read_bytes(), kind)
            for route, (name, kind) in _REACT_ASSETS.items()
        }
    except FileNotFoundError:
        assets = {}
    if assets and all(content for content, _ in assets.values()):
        return assets
    if required:
        raise EpisodeError(
            "React assets are missing or empty. Build the frontend before using --react"
        )
    return {}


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

    def __init__(
        self,
        workspaces: list[Path],
        port: int,
        *,
        import_dir: Path | None = None,
        backend: BackendFactory | None = None,
        summary_runner: Runner | None = None,
        summary_usage_events: bool = False,
        gateway: "PreviewGateway | None" = None,
        react_ui: bool | None = False,
    ) -> None:
        if len(workspaces) > 12 or (not workspaces and import_dir is None):
            raise EpisodeError("Select up to 12 completed workspaces or provide --import-dir")
        self.react_assets = {} if react_ui is False else _react_bundle(required=react_ui is True)
        self.inbox = None if import_dir is None else ImportInbox(import_dir)
        self.jobs = None if self.inbox is None else PreviewJobs(self.inbox, backend)
        self.recovery = None if self.inbox is None else PreviewRecovery(self.inbox)
        self.summaries = (
            None
            if self.inbox is None
            else PreviewSummaries(
                self.inbox, summary_runner, usage_events=summary_usage_events, gateway=gateway
            )
        )
        self.workspaces = tuple(path.absolute() for path in workspaces)
        self.prefix = f"/{secrets.token_urlsafe(24)}/"
        self.slots = BoundedSemaphore(12)
        self._uploads = Condition()
        self._closing_imports = False
        self._active_import: socket.socket | None = None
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
        entry = "react/" if self.react_assets else ""
        return f"http://{self.authority}{self.prefix}{entry}"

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

    @contextmanager
    def importing(self, connection: socket.socket) -> Iterator[None]:
        with self._uploads:
            if self._closing_imports:
                raise ImportFailure(HTTPStatus.SERVICE_UNAVAILABLE)
            if self._active_import is not None:
                raise ImportFailure(HTTPStatus.CONFLICT)
            self._active_import = connection
        try:
            yield
        finally:
            with self._uploads:
                self._active_import = None
                self._uploads.notify_all()

    def shutdown(self) -> None:
        if self.summaries is not None:
            self.summaries.request_close()
        super().shutdown()

    def server_close(self) -> None:
        if self.summaries is not None:
            self.summaries.request_close()
        # Read-only handlers remain daemon threads. Stop accepting imports, interrupt
        # a blocked upload read, and wait for upload cleanup or atomic publication.
        super().server_close()
        with self._uploads:
            self._closing_imports = True
            if self._active_import is not None:
                with suppress(OSError):
                    self._active_import.shutdown(socket.SHUT_RD)
            self._uploads.wait_for(lambda: self._active_import is None)
        if self.jobs is not None:
            self.jobs.close()
        if self.summaries is not None:
            self.summaries.close()

    def handle_error(self, request: object, client_address: object) -> None:
        # Broken media connections and private request paths are not console logs.
        pass


class _Handler(BaseHTTPRequestHandler):
    @property
    def preview_server(self) -> PreviewServer:
        return cast(PreviewServer, self.server)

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

    def _body(
        self,
        content: bytes,
        kind: str,
        status: HTTPStatus = HTTPStatus.OK,
        *,
        filename: str | None = None,
    ) -> None:
        self._headers(status, kind, len(content))
        if filename is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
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

    def _route(self) -> str | None:
        if self.headers.get_all("Host") != [
            self.preview_server.authority
        ] or not self.path.startswith(self.preview_server.prefix):
            return None
        return self.path[len(self.preview_server.prefix) :]

    def do_GET(self) -> None:
        route = self._route()
        if route is None:
            self._error(HTTPStatus.NOT_FOUND)
            return
        if route in _ASSETS:
            name, kind = _ASSETS[route]
            self._body(files("autopodcast").joinpath("preview_assets", name).read_bytes(), kind)
            return
        react_asset = self.preview_server.react_assets.get(route)
        if react_asset is not None:
            self._body(*react_asset)
            return
        if route == "episodes.json":
            self._body(json.dumps(self.preview_server.catalog).encode(), "application/json")
            return
        if route == "import.json":
            enabled = self.preview_server.inbox is not None
            config = {"enabled": enabled, "max_bytes": MAX_IMPORT_BYTES if enabled else None}
            self._body(json.dumps(config).encode(), "application/json")
            return
        inbox_list = re.fullmatch(rf"imports\.json(?:\?workspace=({IMPORT_NAME}))?", route)
        if inbox_list and self.preview_server.jobs is not None:
            try:
                catalog = self.preview_server.jobs.catalog(inbox_list[1])
            except (ImportFailure, OSError):
                self._error(HTTPStatus.CONFLICT)
            else:
                self._body(json.dumps(catalog).encode(), "application/json")
            return
        artifact = re.fullmatch(rf"imports/({IMPORT_NAME})/(json|srt|vtt)", route)
        if artifact and self.preview_server.jobs is not None:
            kind = cast(Literal["json", "srt", "vtt"], artifact[2])
            try:
                data = self.preview_server.jobs.artifact(artifact[1], kind)
            except FileNotFoundError:
                self._error(HTTPStatus.NOT_FOUND)
            except (*_ERRORS, ImportFailure):
                self._error(HTTPStatus.CONFLICT)
            else:
                mime = "application/json" if kind == "json" else "text/plain; charset=utf-8"
                self._body(data, mime, filename=f"transcript.{kind}")
            return
        retained = re.fullmatch(rf"imports/({IMPORT_NAME})/recovery(?:/([0-9a-f]{{64}}))?", route)
        if retained is not None:
            self._recovery_get(retained[1], retained[2])
            return
        inbox_episode = re.fullmatch(rf"imports/({IMPORT_NAME})/(summary|note|data|audio)", route)
        if inbox_episode and self.preview_server.summaries is not None:
            self._import_result(inbox_episode[1], inbox_episode[2])
            return
        match = re.fullmatch(r"episode/([0-9]{1,2})/(data|audio)", route)
        if match is None or int(match[1]) >= len(self.preview_server.workspaces):
            self._error(HTTPStatus.NOT_FOUND)
            return
        # Only a numeric slot into explicitly selected workspaces crosses HTTP.
        self._open(int(match[1]), match[2])

    do_HEAD = do_GET

    def do_POST(self) -> None:
        self.close_connection = True
        route = self._route()
        if route is None or (route == "import" and self.preview_server.inbox is None):
            self._error(HTTPStatus.NOT_FOUND)
        elif route == "import":
            self._import()
        else:
            recovery = re.fullmatch(rf"imports/({IMPORT_NAME})/recovery/([0-9a-f]{{64}})", route)
            if recovery is not None:
                self._restore_reply(recovery[1], recovery[2])
                return
            summary = re.fullmatch(
                rf"imports/({IMPORT_NAME})/(prepare-summary|send-summary|stop-summary)", route
            )
            if summary is not None:
                self._summary_action(summary[1], summary[2])
                return
            action = re.fullmatch(rf"imports/({IMPORT_NAME})/(start|pause)", route)
            if action is None:
                self._error(HTTPStatus.NOT_IMPLEMENTED)
            elif self.preview_server.jobs is None:
                self._error(HTTPStatus.NOT_FOUND)
            else:
                self._job_action(action[1], action[2])

    def _write_allowed(self) -> bool:
        return self.headers.get_all("Origin") == [
            f"http://{self.preview_server.authority}"
        ] and self.headers.get_all("X-AutoPodcast-Import") == ["1"]

    def _recovery_get(self, name: str, version: str | None) -> None:
        service = self.preview_server.recovery
        if service is None:
            self._error(HTTPStatus.NOT_FOUND)
            return
        try:
            if version is None:
                filename = None
                data = json.dumps(service.inspect(name)).encode()
            else:
                data, filename = service.download(name, version)
        except FileNotFoundError:
            self._error(HTTPStatus.NOT_FOUND)
        except ImportFailure as exc:
            self._error(exc.status)
        except _ERRORS:
            self._error(HTTPStatus.CONFLICT)
        else:
            self._body(
                data,
                "application/json",
                filename=filename,
            )

    def _restore_reply(self, name: str, version: str) -> None:
        service = self.preview_server.recovery
        if service is None:
            self._error(HTTPStatus.NOT_FOUND)
            return
        if not self._write_allowed():
            self._error(HTTPStatus.FORBIDDEN)
            return
        if (
            self.headers.get_all("Content-Type") != ["application/json"]
            or self.headers.get_all("Transfer-Encoding") is not None
        ):
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,6}", lengths[0]):
            self._error(HTTPStatus.BAD_REQUEST)
            return
        length = int(lengths[0])
        if length > REPLY_LIMIT:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        try:
            issue = service.restore(name, version, self._read_action(length))
        except TimeoutError:
            self._error(HTTPStatus.REQUEST_TIMEOUT)
        except FileNotFoundError:
            self._error(HTTPStatus.NOT_FOUND)
        except ImportFailure as exc:
            self._error(exc.status)
        except JSONInputError:
            self._error(HTTPStatus.BAD_REQUEST)
        except _ERRORS:
            self._error(HTTPStatus.CONFLICT)
        else:
            code = HTTPStatus.OK if issue is None else HTTPStatus.UNPROCESSABLE_ENTITY
            self._body(
                json.dumps(issue or {"state": "validated"}).encode(), "application/json", code
            )

    def _summary_action(self, name: str, action: str) -> None:
        service = self.preview_server.summaries
        if service is None:
            self._error(HTTPStatus.NOT_FOUND)
            return
        if not self._write_allowed():
            self._error(HTTPStatus.FORBIDDEN)
            return
        if (
            self.headers.get_all("Content-Type") != ["application/json"]
            or self.headers.get_all("Transfer-Encoding") is not None
        ):
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,2}", lengths[0]):
            self._error(HTTPStatus.BAD_REQUEST)
            return
        try:
            body = self._read_action(int(lengths[0]))
            if action == "stop-summary":
                service.stop_episode(name, parse_json(StopEpisode, body).run_id)
                receipt, code = {}, HTTPStatus.ACCEPTED
            elif action == "prepare-summary":
                options = parse_json(RootModel[SummaryOptions | GatewayOptions], body).root
                if isinstance(options, GatewayOptions):
                    receipt = service.prepare_gateway(
                        name,
                        options.model,
                        live=options.gateway_live,
                        whole_episode=options.whole_episode,
                    )
                else:
                    receipt = service.prepare(name, options.model, options.effort)
                code = HTTPStatus.OK
            else:
                consent = parse_json(RootModel[SummaryConsent | GatewayConsent], body).root
                if isinstance(consent, GatewayConsent):
                    service.send(
                        name,
                        consent.approval,
                        included_only=consent.gateway_no_paid,
                        gateway_live=consent.gateway_live,
                        whole_episode=consent.whole_episode,
                    )
                else:
                    service.send(name, consent.approval, included_only=consent.included_only)
                receipt, code = {}, HTTPStatus.ACCEPTED
        except JSONInputError:
            self._error(HTTPStatus.BAD_REQUEST)
        except TimeoutError:
            self._error(HTTPStatus.REQUEST_TIMEOUT)
        except FileNotFoundError:
            self._error(HTTPStatus.NOT_FOUND)
        except ImportFailure as exc:
            self._error(exc.status)
        except (*_ERRORS, ProviderError):
            self._error(HTTPStatus.CONFLICT)
        else:
            self._body(json.dumps(receipt).encode(), "application/json", code)

    def _read_action(self, length: int) -> bytes:
        deadline = monotonic() + 5
        buffer = bytearray()
        while len(buffer) < length:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.connection.settimeout(remaining)
            chunk = cast(BufferedReader, self.rfile).read1(length - len(buffer))
            if not chunk:
                raise JSONInputError("Incomplete browser action")
            buffer.extend(chunk)
        return bytes(buffer)

    def _import_result(self, name: str, kind: str) -> None:
        service = self.preview_server.summaries
        assert service is not None and self.preview_server.inbox is not None
        with ExitStack() as stack:
            media = None
            try:
                if kind == "summary":
                    data = json.dumps(service.status(name)).encode()
                elif kind == "note":
                    data = service.note(name)
                else:
                    path, identity = stack.enter_context(
                        self.preview_server.inbox.open_episode(name, shared=True)
                    )
                    media = stack.enter_context(_open_locked_preview(path, identity))
                    data = media[0].model_dump_json().encode() if kind == "data" else b""
            except FileNotFoundError:
                self._error(HTTPStatus.NOT_FOUND)
                return
            except (*_ERRORS, ImportFailure):
                self._error(HTTPStatus.CONFLICT)
                return
            if kind == "audio" and media is not None:
                preview, audio = media
                self._audio(audio, preview.audio.size_bytes)
            elif kind == "note":
                self._body(data, "text/plain; charset=utf-8", filename="Podcast.md")
            else:
                self._body(data, "application/json")

    def _job_action(self, name: str, action: str) -> None:
        jobs = self.preview_server.jobs
        assert jobs is not None
        if not self._write_allowed():
            self._error(HTTPStatus.FORBIDDEN)
            return
        if (
            self.headers.get_all("Content-Length") not in (None, ["0"])
            or self.headers.get_all("Transfer-Encoding") is not None
        ):
            self._error(HTTPStatus.BAD_REQUEST)
            return
        try:
            if action == "start":
                jobs.start(name)
            else:
                jobs.pause(name)
        except FileNotFoundError:
            self._error(HTTPStatus.NOT_FOUND)
        except ImportFailure as exc:
            self._error(exc.status)
        except _ERRORS:
            self._error(HTTPStatus.CONFLICT)
        else:
            self._body(b"{}", "application/json", HTTPStatus.ACCEPTED)

    def _import(self) -> None:
        inbox = self.preview_server.inbox
        assert inbox is not None
        if not self._write_allowed():
            self._error(HTTPStatus.FORBIDDEN)
            return
        if self.headers.get_all("Content-Type") != ["application/octet-stream"] or (
            self.headers.get_all("Transfer-Encoding") is not None
        ):
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
            self._error(HTTPStatus.BAD_REQUEST)
            return
        titles = self.headers.get_all("X-AutoPodcast-Title") or []
        if len(titles) > 1:
            self._error(HTTPStatus.BAD_REQUEST)
            return
        deadline = monotonic() + IMPORT_READ_SECONDS

        def read_chunk(size: int) -> bytes:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.connection.settimeout(min(remaining, 10))
            # Default StreamRequestHandler uses a BufferedReader. read1 does not
            # wait to fill the entire chunk before rechecking the deadline.
            return cast(BufferedReader, self.rfile).read1(size)

        try:
            title = decode_title(titles[0]) if titles else None
            with self.preview_server.importing(self.connection):
                receipt = inbox.receive(int(lengths[0]), read_chunk, _media_type, title=title)
        except ImportFailure as exc:
            self._error(exc.status)
        except TimeoutError:
            self._error(HTTPStatus.REQUEST_TIMEOUT)
        except EpisodeError:
            self._error(HTTPStatus.CONFLICT)
        except (OSError, IngestionError):
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR)
        else:
            self._body(
                json.dumps(
                    {
                        "workspace": receipt.workspace,
                        "state": "transcription_pending",
                        "inbox_moved": receipt.inbox_moved,
                    }
                ).encode(),
                "application/json",
                HTTPStatus.CREATED,
            )

    def _open(self, index: int, kind: str) -> None:
        # Keep failures before headers separate from mid-stream disconnects.
        workspace = self.preview_server.workspaces[index]
        expected, episode_id = self.preview_server.identity[index]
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


def serve_preview(
    workspaces: list[Path],
    port: int,
    ready: Callable[[str], None],
    *,
    import_dir: Path | None = None,
    backend: BackendFactory | None = None,
    summary_runner: Runner | None = None,
    summary_usage_events: bool = False,
    gateway: "PreviewGateway | None" = None,
    react_ui: bool | None = False,
) -> None:
    with PreviewServer(
        workspaces,
        port,
        import_dir=import_dir,
        backend=backend,
        summary_runner=summary_runner,
        summary_usage_events=summary_usage_events,
        gateway=gateway,
        react_ui=react_ui,
    ) as server:
        ready(server.url)
        server.serve_forever()
