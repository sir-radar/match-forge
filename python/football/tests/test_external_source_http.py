"""The bounded HTTPS reader reports socket failures per URL instead of raising them."""

from __future__ import annotations

import errno
import socket
import ssl

import pytest
from football.product import external_source_http as http
from football.product.external_source_http import SourceAccessError, SourceReader


@pytest.mark.parametrize(
    "failure",
    [
        OSError(errno.EHOSTUNREACH, "No route to host"),
        ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
        TimeoutError("timed out"),
        ssl.SSLCertVerificationError(
            1, "certificate verify failed: unable to get local issuer certificate"
        ),
    ],
)
def test_socket_failures_are_transport_failures(
    monkeypatch: pytest.MonkeyPatch, failure: OSError
) -> None:
    def request(*_args: object, **_kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(http, "_request", request)
    with pytest.raises(SourceAccessError) as raised:
        SourceReader("https://example.org/")("https://example.org/fixtures")
    assert raised.value.code == "TRANSPORT_FAILED"
    assert "valid HTTPS response (" in str(raised.value)


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("The read operation timed out"),
        ssl.SSLCertVerificationError(1, "certificate verify failed"),
    ],
)
def test_a_robots_check_that_cannot_connect_is_a_transport_failure(
    monkeypatch: pytest.MonkeyPatch, failure: OSError
) -> None:
    # The browser fallback asks the robots policy directly; a TLS or timeout
    # failure there used to crash the whole inspection (#486).
    def request(*_args: object, **_kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(http, "_request", request)
    with pytest.raises(SourceAccessError) as raised:
        SourceReader("https://example.org/").allows("https://example.org/fixtures")
    assert raised.value.code == "TRANSPORT_FAILED"


def test_ipv4_is_tried_first_and_an_unreachable_address_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addresses = ("2001:db8::1", "93.184.215.14", "2001:db8::2", "93.184.215.15")
    assert http._connect_order(addresses) == (
        "93.184.215.14",
        "93.184.215.15",
        "2001:db8::1",
        "2001:db8::2",
    )
    tried: list[str] = []

    def create_connection(target: tuple[str, int], _timeout: float) -> object:
        tried.append(target[0])
        raise OSError(errno.EHOSTUNREACH, "No route to host")

    monkeypatch.setattr(socket, "create_connection", create_connection)
    with pytest.raises(OSError):
        http._PinnedHTTPS("example.org", addresses).connect()
    assert tried == ["93.184.215.14", "93.184.215.15", "2001:db8::1", "2001:db8::2"]


@pytest.mark.parametrize("status", [401, 403, 404])
def test_an_unavailable_robots_file_has_no_rules(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    def request(
        url: object, extra_types: frozenset[str] = frozenset()
    ) -> tuple[int, str, str, bytes]:
        if getattr(url, "path", "") == "/robots.txt":
            return status, "", "application/json", b'{"message":"Forbidden"}'
        return 200, "", "application/json", b"[]"

    monkeypatch.setattr(http, "_request", request)
    page = SourceReader("https://api.example.org/")("https://api.example.org/v2/matches")
    assert page.raw == b"[]"


def test_a_rate_limited_robots_file_is_not_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "_request", lambda *_a, **_k: (429, "", "text/plain", b""))
    with pytest.raises(SourceAccessError) as raised:
        SourceReader("https://api.example.org/")("https://api.example.org/v2/matches")
    assert raised.value.code == "RATE_LIMITED"


def test_a_robots_file_redirected_to_another_host_is_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def request(
        url: object, extra_types: frozenset[str] = frozenset()
    ) -> tuple[int, str, str, bytes]:
        host, path = getattr(url, "hostname", ""), getattr(url, "path", "")
        if (host, path) == ("api.example.org", "/robots.txt"):
            return 301, "https://www.example.org/robots.txt", "text/html", b""
        if path == "/robots.txt":
            return 200, "", "text/plain", b"User-agent: *\nDisallow: /private\n"
        return 200, "", "application/json", b"[]"

    monkeypatch.setattr(http, "_request", request)
    reader = SourceReader("https://api.example.org/")
    assert reader("https://api.example.org/v5/matches").raw == b"[]"
    with pytest.raises(SourceAccessError) as denied:
        reader("https://api.example.org/private/x")
    assert denied.value.code == "ROBOTS_DENIED"


def test_transient_retries_and_failures_share_the_request_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses = iter((404, 503, 200))
    monkeypatch.setattr(http, "_MAX_REQUESTS", 3)
    monkeypatch.setattr(http, "sleep", lambda _: None)
    monkeypatch.setattr(http, "_request", lambda *_a: (next(statuses), "", "text/plain", b"pick"))
    reader = SourceReader("https://example.org/")
    assert reader("https://example.org/picks").body == "pick"
    assert reader.requests == 3
    with pytest.raises(SourceAccessError, match="request budget"):
        reader("https://example.org/archive")


def test_address_budget_reserves_ipv6_when_many_ipv4_addresses_are_returned() -> None:
    addresses = tuple(f"93.184.215.{index}" for index in range(1, 8))
    assert http._connect_order((*addresses, "2001:db8::1")) == (*addresses[:5], "2001:db8::1")


def _robots_site(monkeypatch: pytest.MonkeyPatch, robots: str) -> list[float]:
    waits: list[float] = []

    def request(
        url: object, extra_types: frozenset[str] = frozenset()
    ) -> tuple[int, str, str, bytes]:
        if getattr(url, "path", "") == "/robots.txt":
            return 200, robots, "text/plain", robots.encode()
        return 200, "", "application/json", b"[]"

    monkeypatch.setattr(http, "_request", request)
    monkeypatch.setattr(http, "sleep", waits.append)
    return waits


def test_the_reader_waits_out_the_robots_crawl_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = _robots_site(monkeypatch, "User-agent: *\nCrawl-delay: 30\nAllow: /\n")
    reader = SourceReader("https://www.example.org/")
    reader("https://www.example.org/results/1")
    reader("https://www.example.org/results/2")
    assert len(waits) == 1 and 29 < waits[0] <= 30


def test_a_crawl_delay_beyond_a_bounded_run_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _robots_site(monkeypatch, "User-agent: *\nCrawl-delay: 600\n")
    with pytest.raises(SourceAccessError) as raised:
        SourceReader("https://www.example.org/")("https://www.example.org/results/1")
    assert raised.value.code == "CRAWL_DELAY_TOO_LONG"


def test_a_server_that_closes_without_answering_is_retried_after_the_crawl_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from http.client import RemoteDisconnected

    robots = "User-agent: *\nCrawl-delay: 30\nAllow: /\n"
    closed = [True]
    waits: list[float] = []

    def request(
        url: object, extra_types: frozenset[str] = frozenset()
    ) -> tuple[int, str, str, bytes]:
        if getattr(url, "path", "") == "/robots.txt":
            return 200, robots, "text/plain", robots.encode()
        if closed.pop() if closed else False:
            raise RemoteDisconnected("Remote end closed connection without response")
        return 200, "", "application/json", b"[]"

    monkeypatch.setattr(http, "_request", request)
    monkeypatch.setattr(http, "sleep", waits.append)
    reader = SourceReader("https://www.example.org/")
    assert reader("https://www.example.org/results/1").raw == b"[]"
    assert waits == [30.0]
