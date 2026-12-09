"""Exercise bounded range transfers without opening sockets."""

import io
from collections.abc import Iterator
from contextlib import contextmanager
from email.message import Message
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from autopodcast.datasets.dataset_http import DatasetError, Download, RangeFile

URL = "https://huggingface.co/example"


class Response(io.BytesIO):
    def __init__(
        self, data: bytes, headers: dict[str, str] | None = None, *, status: int = 206
    ) -> None:
        super().__init__(data)
        self.status = status
        self.headers = headers or {}


def test_ranges_and_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    source = b"PAR1foobar"
    requests = []

    def respond(request: Request) -> Response:
        interval = request.headers["Range"]
        requests.append(interval)
        start, end = map(int, interval.removeprefix("bytes=").split("-"))
        data = source[start : end + 1]
        return Response(data, {"Content-Range": f"bytes {start}-{end}/{len(source)}"})

    download = Download(limit=8, timeout=1, retries=0)
    monkeypatch.setattr(download, "_open", respond)
    with RangeFile(download, URL) as remote:
        assert remote.seek(-4, io.SEEK_END) == 6
        assert remote.read() == b"obar"
        assert remote.read() == b""
        remote.seek(4)
        with pytest.raises(DatasetError, match="budget"):
            remote.read(1)
    assert requests == ["bytes=0-3", "bytes=6-9"]
    assert download.transferred == 8


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (Response(b"junk", status=200), "Selective"),
        (Response(b"ju", {"Content-Range": "bytes 1-2/10"}), "inconsistent"),
        (Response(b"junk", {"Content-Length": "10"}), "size limit"),
    ],
)
def test_refuses_bad_range(
    monkeypatch: pytest.MonkeyPatch, response: Response, message: str
) -> None:
    download = Download(8, 1, 0)
    monkeypatch.setattr(download, "_open", lambda request: response)
    with pytest.raises(DatasetError, match=message):
        download.get(URL, offset=0, maximum=4)
    assert download.transferred == 0


def test_interrupted_range_retries_and_counts_partial_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    download = Download(6, 1, 2)
    sleeps: list[float] = []
    responses = iter([b"PA", b"PAR1"])
    monkeypatch.setattr("autopodcast.dataset_http.time.sleep", sleeps.append)
    monkeypatch.setattr(
        download,
        "_open",
        lambda request: Response(next(responses), {"Content-Range": "bytes 0-3/10"}),
    )
    assert download.get(URL, offset=0, maximum=4) == (b"PAR1", 10)
    assert download.transferred == 6
    assert sleeps == [1]


def test_timeouts_stop_at_retry_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    download = Download(64, 0.25, 2)
    sleeps: list[float] = []
    requests = []

    @contextmanager
    def timeout(request: Request) -> Iterator[Response]:
        requests.append(request.full_url)
        raise TimeoutError
        yield Response(b"")  # pragma: no cover

    monkeypatch.setattr("autopodcast.dataset_http.time.sleep", sleeps.append)
    monkeypatch.setattr(download, "_open", timeout)
    with pytest.raises(DatasetError, match=r"3 attempts \(TimeoutError\)"):
        download.get(URL, maximum=4)
    assert requests == [URL, URL, URL]
    assert sleeps == [1, 2]


def test_http_redirect_cannot_leave_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    download = Download(64, 1, 0)
    headers = Message()
    headers["Location"] = "https://localhost/payload"

    def redirect(request: Request, timeout: float) -> Response:
        assert timeout == 1
        raise HTTPError(request.full_url, 302, "redirect", headers, io.BytesIO(b""))

    monkeypatch.setattr(download.opener, "open", redirect)
    with pytest.raises(DatasetError, match="Unexpected dataset download endpoint"):
        download.get(URL, maximum=4)


def test_redirect_preserves_range_and_rebuilds_host(monkeypatch: pytest.MonkeyPatch) -> None:
    download = Download(64, 1, 0)
    headers = Message()
    headers["Location"] = "https://us.aws.cdn.hf.co/shard"
    requests = []

    def respond(request: Request, timeout: float) -> Response:
        requests.append(request)
        if request.full_url == URL:
            request.add_unredirected_header("Host", "huggingface.co")
            raise HTTPError(URL, 302, "redirect", headers, io.BytesIO(b"ignored"))
        assert request.get_header("Host") is None
        assert request.get_header("Range") == "bytes=0-3"
        return Response(b"PAR1", {"Content-Range": "bytes 0-3/64"})

    monkeypatch.setattr(download.opener, "open", respond)
    assert download.get(URL, maximum=4, offset=0) == (b"PAR1", 64)
    assert len(requests) == 2
    assert download.transferred == 4
