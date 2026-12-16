import io
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ssl import SSLCertVerificationError
from threading import Thread
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest
from football.product.probability_benchmarks import _http_get as benchmark_http_get
from football.providers.base import (
    ProviderFetchError,
    ProviderIncompleteBodyError,
    UrllibHttpTransport,
    _ClosedRedirectBodyHandler,
    read_bounded,
    retry_after_seconds,
)


def test_body_size_content_length_and_elapsed_work_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ProviderFetchError, match="exceeds"):
        read_bounded(io.BytesIO(b"12345"), max_bytes=4, timeout_seconds=1)
    response = io.BytesIO(b"small")
    response.headers = {"Content-Length": "100000"}  # type: ignore[attr-defined]
    with pytest.raises(ProviderFetchError, match="exceeds"):
        read_bounded(response, max_bytes=10, timeout_seconds=1)
    clocks = iter([0.0, 2.0])
    monkeypatch.setattr("football.providers.base.monotonic", lambda: next(clocks))
    with pytest.raises(ProviderFetchError, match="deadline"):
        read_bounded(io.BytesIO(b"valid"), max_bytes=10, timeout_seconds=1)


def test_redirect_closes_unbounded_body_without_reading_and_strips_cross_origin_credentials() -> (
    None
):
    class Body(io.BytesIO):
        def read(self, *_args: Any, **_kwargs: Any) -> bytes:
            raise AssertionError("redirect body must never be drained")

    class Opener:
        request: Request | None = None

        def open(self, request: Request, **_kwargs: object) -> bytes:
            self.request = request
            return b"redirected"

    original = Request(
        "https://origin.example/source",
        headers={
            "Authorization": "dummy",
            "x-apisports-key": "dummy",
            "Accept": "application/json",
        },
    )
    original.timeout = 1
    body = Body(b"oversized redirect body")
    headers = Message()
    headers["Location"] = "https://destination.example/next"
    handler = _ClosedRedirectBodyHandler()
    opener = Opener()
    handler.parent = opener  # type: ignore[assignment]
    assert handler.http_error_302(original, body, 302, "redirect", headers) == b"redirected"
    assert body.closed
    assert opener.request is not None
    assert opener.request.get_header("Authorization") is None
    assert opener.request.get_header("X-apisports-key") is None
    assert opener.request.get_header("Accept") == "application/json"


class _Root(str):
    """Server base URL that also exposes the request paths the server received."""

    __slots__ = ("requests",)
    requests: list[str]

    def __new__(cls, value: str, requests: list[str]) -> "_Root":
        root = super().__new__(cls, value)
        root.requests = requests
        return root


@contextmanager
def server() -> Any:
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            requests.append(self.path)
            if self.path == "/truncated" or (
                self.path == "/recovers" and requests.count("/recovers") == 1
            ):
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b"a,b\n1,2\n")
                return
            if self.path == "/declared":
                self.send_response(200)
                self.send_header("Content-Length", "100000")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if self.path == "/chunked":
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                self.wfile.write(b"5\r\n12345\r\n0\r\n\r\n" if self.path == "/chunked" else b"[]")
            except (BrokenPipeError, ConnectionResetError):
                # Expected when a bounded client rejects a body and closes its socket.
                return

    listener = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    try:
        yield _Root(f"http://127.0.0.1:{listener.server_port}", requests)
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=1)


def test_real_valid_declared_and_chunked_downloads_are_bounded() -> None:
    with server() as root:
        transport = UrllibHttpTransport()
        assert transport.get(root + "/valid", timeout_seconds=1, max_bytes=4) == b"[]"
        for path in ["/declared", "/chunked"]:
            with pytest.raises(ProviderFetchError, match="exceeds"):
                transport.get(root + path, timeout_seconds=1, max_bytes=4)


def test_body_shorter_than_content_length_is_rejected() -> None:
    response = io.BytesIO(b"a,b\n1,2\n")
    response.headers = {"Content-Length": "1000"}  # type: ignore[attr-defined]
    with pytest.raises(ProviderIncompleteBodyError, match="8 of 1000 declared bytes"):
        read_bounded(response, max_bytes=10_000, timeout_seconds=1)

    complete = io.BytesIO(b"a,b\n1,2\n")
    complete.headers = {"Content-Length": "8"}  # type: ignore[attr-defined]
    assert read_bounded(complete, max_bytes=10_000, timeout_seconds=1) == b"a,b\n1,2\n"

    chunked = io.BytesIO(b"12345")
    chunked.headers = {  # type: ignore[attr-defined]
        "Content-Length": "1000",
        "Transfer-Encoding": "chunked",
    }
    assert read_bounded(chunked, max_bytes=10_000, timeout_seconds=1) == b"12345"


def test_truncated_download_is_retried_then_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    monkeypatch.setattr("football.providers.base.sleep", delays.append)
    with server() as root:
        with pytest.raises(
            ProviderFetchError,
            match=r"attempt 4/4; exception=ProviderIncompleteBodyError; http_status=none",
        ):
            UrllibHttpTransport().get(root + "/truncated", timeout_seconds=1, max_bytes=10_000)
        assert root.requests == ["/truncated"] * 4
        assert delays == [1.0, 2.0, 4.0]

        assert (
            UrllibHttpTransport().get(root + "/recovers", timeout_seconds=1, max_bytes=10_000)
            == b"[]"
        )
        assert root.requests.count("/recovers") == 2


def test_benchmark_fetch_uses_the_bounded_reader() -> None:
    with server() as root:
        assert benchmark_http_get(root + "/valid", {}) == b"[]"
        with pytest.raises(ProviderIncompleteBodyError):
            benchmark_http_get(root + "/truncated", {})


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("7", 7.0),
        ("0", 0.0),
        ("-3", 0.0),
        ("999", 30.0),
        ("nan", None),
        ("Wed, 21 Oct 2026 07:28:00 GMT", None),
    ],
)
def test_retry_after_seconds_is_parsed_and_capped(
    header: str | None, expected: float | None
) -> None:
    assert retry_after_seconds(header) == expected


@pytest.mark.parametrize(("header", "expected"), [("7", [7.0]), ("soon", [1.0])])
def test_transport_waits_for_retry_after_on_a_retryable_status(
    monkeypatch: pytest.MonkeyPatch, header: str, expected: list[float]
) -> None:
    attempts = 0
    delays: list[float] = []

    class Response(io.BytesIO):
        headers = Message()
        status = 200

    def fetch(*_args: object, **_kwargs: object) -> Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            headers = Message()
            headers["Retry-After"] = header
            raise HTTPError("https://example.test/data.json", 429, "slow down", headers, None)
        return Response(b"[]")

    monkeypatch.setattr("football.providers.base.open_bounded", fetch)
    monkeypatch.setattr("football.providers.base.sleep", delays.append)

    assert (
        UrllibHttpTransport().get("https://example.test/data.json", timeout_seconds=1, max_bytes=4)
        == b"[]"
    )
    assert delays == expected


def test_transport_does_not_retry_a_certificate_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0
    delays: list[float] = []

    def untrusted(*_args: object, **_kwargs: object) -> None:
        nonlocal attempts
        attempts += 1
        raise URLError(SSLCertVerificationError("certificate verify failed"))

    monkeypatch.setattr("football.providers.base.open_bounded", untrusted)
    monkeypatch.setattr("football.providers.base.sleep", delays.append)

    with pytest.raises(ProviderFetchError, match="attempt 1/4; exception=URLError"):
        UrllibHttpTransport().get("https://example.test/data.json", timeout_seconds=1, max_bytes=4)
    assert attempts == 1
    assert delays == []


def test_gzip_is_requested_only_when_opted_in_and_bounded_after_decompression() -> None:
    import gzip

    from football.providers.base import _decoded_body

    assert "Accept-Encoding" not in UrllibHttpTransport()._headers()
    assert UrllibHttpTransport(compressed=True)._headers()["Accept-Encoding"] == "gzip"
    body = gzip.compress(b"x" * 100)
    assert _decoded_body(body, "gzip", 100, "u") == b"x" * 100
    assert _decoded_body(b"plain", None, 100, "u") == b"plain"
    with pytest.raises(ProviderFetchError, match="exceeds 99 bytes"):
        _decoded_body(body, "gzip", 99, "u")  # a small body may not expand past the bound
    with pytest.raises(ProviderIncompleteBodyError, match="ended early"):
        _decoded_body(body[:-8], "gzip", 100, "u")
    with pytest.raises(ProviderFetchError, match="invalid"):
        _decoded_body(b"not gzip", "gzip", 100, "u")


def test_pooled_transport_enforces_bounds_content_length_deadline_and_gzip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gzip

    import urllib3.exceptions

    class FakePooledResponse:
        def __init__(
            self,
            chunks: list[bytes],
            *,
            status: int = 200,
            headers: dict[str, str] | None = None,
            stream_error: BaseException | None = None,
        ) -> None:
            self._chunks = chunks
            self.status = status
            self.reason = "ERR"
            self.headers = headers or {"Content-Type": "application/json"}
            self._stream_error = stream_error
            self.released = False

        def stream(self, *_args: object, **_kwargs: object) -> Any:
            yield from self._chunks
            if self._stream_error is not None:
                raise self._stream_error

        def release_conn(self) -> None:
            self.released = True

    class FakePool:
        def __init__(self, outcomes: list[FakePooledResponse | BaseException]) -> None:
            self._outcomes = iter(outcomes)
            self.calls = 0

        def request(self, *_args: object, **_kwargs: object) -> FakePooledResponse:
            self.calls += 1
            outcome = next(self._outcomes)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    delays: list[float] = []
    monkeypatch.setattr("football.providers.base.sleep", delays.append)

    transport = UrllibHttpTransport(keep_alive=True, max_attempts=3)

    # Invalid transport limits fail immediately.
    with pytest.raises(ProviderFetchError, match="positive finite"):
        transport.get_response("https://example.test/x", timeout_seconds=0, max_bytes=10)

    # Declared Content-Length exceeding max_bytes fails immediately without retrying.
    oversized_declared = FakePooledResponse(
        [b"hi"], headers={"Content-Type": "text/plain", "Content-Length": "100"}
    )
    transport._pool = FakePool([oversized_declared])
    with pytest.raises(ProviderFetchError, match="exceeds 10 bytes"):
        transport.get_response("https://example.test/oversized", timeout_seconds=1, max_bytes=10)
    assert oversized_declared.released
    assert transport._pool.calls == 1

    # Invalid Content-Length fails immediately.
    bad_len = FakePooledResponse(
        [b"hi"], headers={"Content-Type": "text/plain", "Content-Length": "abc"}
    )
    transport._pool = FakePool([bad_len])
    with pytest.raises(ProviderFetchError, match="invalid provider Content-Length"):
        transport.get_response("https://example.test/badlen", timeout_seconds=1, max_bytes=10)
    assert bad_len.released

    # Truncated body is retried and recovers on second attempt.
    truncated = FakePooledResponse(
        [b"12"], headers={"Content-Type": "text/plain", "Content-Length": "10"}
    )
    recovered = FakePooledResponse(
        [b"12345"], headers={"Content-Type": "text/plain", "Content-Length": "5"}
    )
    transport._pool = FakePool([truncated, recovered])
    delays.clear()
    res = transport.get_response("https://example.test/recover", timeout_seconds=1, max_bytes=10)
    assert res.payload == b"12345"
    assert truncated.released and recovered.released
    assert delays == [1.0]

    # Streaming read failure is retried and then fails closed.
    stream_fail = FakePooledResponse(
        [b"12"],
        stream_error=urllib3.exceptions.ReadTimeoutError(
            None, "https://example.test", "read timeout"
        ),
    )
    stream_ok = FakePooledResponse([b"ok"])
    transport._pool = FakePool([stream_fail, stream_ok])
    delays.clear()
    assert transport.get("https://example.test/stream", timeout_seconds=1, max_bytes=10) == b"ok"
    assert stream_fail.released and delays == [1.0]

    # Body-read deadline exceeded during streaming fails immediately without retry.
    with monkeypatch.context() as ctx:
        clocks = iter([0.0, 2.0])
        ctx.setattr("football.providers.base.monotonic", lambda: next(clocks))
        slow = FakePooledResponse([b"1234"])
        transport._pool = FakePool([slow])
        with pytest.raises(ProviderFetchError, match="deadline"):
            transport.get_response("https://example.test/slow", timeout_seconds=1, max_bytes=10)
        assert slow.released
        assert transport._pool.calls == 1

    # Gzip decompression, truncation, and expansion limits on pooled path.
    gz = gzip.compress(b"hello-world")
    gz_resp = FakePooledResponse(
        [gz],
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    transport._pool = FakePool([gz_resp])
    assert (
        transport.get_response("https://example.test/gz", timeout_seconds=1, max_bytes=64).payload
        == b"hello-world"
    )

    gz_bad = FakePooledResponse(
        [b"not-gzip"],
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    transport._pool = FakePool([gz_bad])
    with pytest.raises(ProviderFetchError, match="invalid"):
        transport.get_response("https://example.test/gzbad", timeout_seconds=1, max_bytes=64)

    # Certificate verification failure must NEVER be retried on pooled path.
    cert_err = urllib3.exceptions.SSLError(SSLCertVerificationError("certificate verify failed"))
    transport._pool = FakePool([cert_err])
    delays.clear()
    with pytest.raises(ProviderFetchError, match="attempt 1/3; exception=SSLError"):
        transport.get_response("https://example.test/tls", timeout_seconds=1, max_bytes=64)
    assert transport._pool.calls == 1
    assert delays == []

    # Retryable 429 respects Retry-After; non-retryable 404 and 302 redirect fail immediately.
    too_many = FakePooledResponse([], status=429, headers={"Retry-After": "3"})
    ok_after_429 = FakePooledResponse([b"done"])
    transport._pool = FakePool([too_many, ok_after_429])
    delays.clear()
    assert transport.get("https://example.test/rl", timeout_seconds=1, max_bytes=64) == b"done"
    assert delays == [3.0]

    not_found = FakePooledResponse([], status=404, headers={})
    transport._pool = FakePool([not_found])
    with pytest.raises(ProviderFetchError, match="http_status=404"):
        transport.get("https://example.test/404", timeout_seconds=1, max_bytes=64)

    redirect = FakePooledResponse([], status=302, headers={"Location": "https://other.test"})
    transport._pool = FakePool([redirect])
    with pytest.raises(ProviderFetchError, match="redirect refused: 302"):
        transport.get("https://example.test/302", timeout_seconds=1, max_bytes=64)


def test_pitchapi_transport_does_not_retry_certificate_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.providers.pitchapi import UrllibPitchApiTransport

    attempts = 0
    delays: list[float] = []

    def untrusted(*_args: object, **_kwargs: object) -> None:
        nonlocal attempts
        attempts += 1
        raise URLError(SSLCertVerificationError("certificate verify failed"))

    monkeypatch.setattr("football.providers.pitchapi.open_bounded", untrusted)
    transport = UrllibPitchApiTransport(max_attempts=3, sleep_fn=delays.append)
    with pytest.raises(ProviderFetchError, match="PitchAPI transport failed"):
        transport.get(
            "https://api.pitchapi.dev/v1/matches",
            api_key="test-key",
            connection_timeout_seconds=1.0,
            request_timeout_seconds=1.0,
            max_bytes=1024,
        )
    assert attempts == 1
    assert delays == []
