"""Metered HTTPS requests for public Hugging Face dataset objects."""

import io
import re
import time
from http.client import HTTPException, IncompleteRead
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MIB = 1024 * 1024
_CHUNK = 64 * 1024
_TRANSIENT = {408, 429, 500, 502, 503, 504}


class DatasetError(Exception):
    """A dataset action failed with a message safe to display."""


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.port not in (None, 443)
        or not (host in {"huggingface.co", "cdn-lfs.huggingface.co"} or host.endswith(".cdn.hf.co"))
    ):
        raise DatasetError("Unexpected dataset download endpoint")


class _Redirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        # Follow redirects ourselves. The standard handler buffers redirect response bodies.
        return None


class Download:
    def __init__(self, limit: int, timeout: float, retries: int) -> None:
        self.limit = limit
        self.timeout = timeout
        self.retries = retries
        self.transferred = 0
        self.reported = 0
        # A dedicated opener uses no Hugging Face session, credentials or cookies.
        self.opener = build_opener(ProxyHandler({}), _Redirect())

    def _consume(self, size: int) -> None:
        self.transferred += size
        if self.transferred - self.reported >= 16 * MIB:
            self.reported = self.transferred
            print(f"Received {self.transferred:,} dataset body bytes")
        if self.transferred > self.limit:
            raise DatasetError("Network download budget exceeded; raise --max-download-mb")

    def _open(self, request: Request) -> Any:
        for _ in range(6):
            try:
                return self.opener.open(request, timeout=self.timeout)
            except HTTPError as exc:
                if exc.code not in {301, 302, 303, 307, 308}:
                    raise
                exc.close()
                location = exc.headers.get("Location")
                if not location:
                    raise DatasetError("Dataset redirect lacks a destination") from None
                url = urljoin(request.full_url, location)
                _check_url(url)
                request = Request(url, headers=dict(request.headers))
        raise DatasetError("Too many redirects while opening a dataset object")

    def get(
        self, url: str, *, maximum: int, offset: int | None = None, total: int | None = None
    ) -> tuple[bytes, int]:
        _check_url(url)
        headers = {"Accept-Encoding": "identity"}
        if offset is not None:
            headers["Range"] = f"bytes={offset}-{offset + maximum - 1}"
        failure = "network error"
        for attempt in range(self.retries + 1):
            if offset is not None and maximum > self.limit - self.transferred:
                raise DatasetError("Network download budget exceeded; raise --max-download-mb")
            try:
                return self._read(Request(url, headers=headers), maximum, offset, total)
            except HTTPError as exc:
                exc.close()
                if exc.code not in _TRANSIENT:
                    raise DatasetError(
                        f"Dataset server returned HTTP {exc.code}; check access and pinned revision"
                    ) from None
                failure = f"HTTP {exc.code}"
            except (URLError, OSError, HTTPException) as exc:
                failure = type(exc).__name__
            if attempt < self.retries:
                time.sleep(2**attempt)
        raise DatasetError(f"Dataset download failed after {self.retries + 1} attempts ({failure})")

    def _read(
        self, request: Request, maximum: int, offset: int | None, total: int | None
    ) -> tuple[bytes, int]:
        deadline = time.monotonic() + self.timeout
        with self._open(request) as response:
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise DatasetError("Unexpected content encoding in dataset response")
            limit = min(maximum, self.limit - self.transferred)
            declared = response.headers.get("Content-Length")
            if declared is not None and (not declared.isdecimal() or int(declared) > limit):
                raise DatasetError("Dataset response exceeds the request or download size limit")
            resource_size = 0
            if offset is not None:
                match = re.fullmatch(
                    r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
                )
                if response.status != 206 or match is None:
                    raise DatasetError("Selective HTTPS range unavailable; full download refused")
                start, stop, resource_size = map(int, match.groups())
                if (
                    (start, stop) != (offset, offset + maximum - 1)
                    or stop >= resource_size
                    or (total is not None and total != resource_size)
                    or (declared is not None and int(declared) != maximum)
                ):
                    raise DatasetError("Dataset server returned an inconsistent byte range")
            elif response.status != 200:
                raise DatasetError("Unexpected dataset metadata response")

            body = bytearray()
            expected = (
                maximum if offset is not None else (int(declared) if declared is not None else None)
            )
            while expected is None or len(body) < expected:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                remaining = limit - len(body)
                if not remaining:
                    raise DatasetError("Dataset response exhausted the request size limit")
                try:
                    chunk = cast(bytes, response.read1(min(_CHUNK, remaining)))
                except IncompleteRead as exc:
                    self._consume(len(exc.partial))
                    raise
                self._consume(len(chunk))
                if len(chunk) > remaining:
                    raise DatasetError("Dataset response exceeds the request size limit")
                if not chunk:
                    break
                body.extend(chunk)
            if expected is not None and len(body) != expected:
                raise IncompleteRead(bytes(body), expected - len(body))
            return bytes(body), resource_size


class RangeFile(io.RawIOBase):
    """Seekable Parquet input that reads only requested byte ranges."""

    def __init__(self, download: Download, url: str) -> None:
        super().__init__()
        self.download = download
        self.url = url
        magic, self.size = download.get(url, maximum=4, offset=0)
        if magic != b"PAR1":
            raise DatasetError("Invalid Parquet shard header")
        self.position = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.size}
        if whence not in base or (position := base[whence] + offset) < 0:
            raise ValueError("invalid seek")
        self.position = position
        return position

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            raise ValueError("I/O operation on a closed shard")
        available = max(0, self.size - self.position)
        length = available if size < 0 else min(size, available)
        if not length:
            return b""
        result, _ = self.download.get(
            self.url, maximum=length, offset=self.position, total=self.size
        )
        self.position += len(result)
        return result
