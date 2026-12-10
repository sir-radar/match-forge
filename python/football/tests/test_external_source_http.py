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


def test_allows_permits_valid_public_urls_without_robots_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def request(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("robots.txt should not be fetched")

    monkeypatch.setattr(http, "_request", request)
    assert SourceReader("https://example.org/").allows("https://example.org/fixtures") is True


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


def test_robots_txt_is_ignored_for_page_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_paths: list[str] = []

    def request(
        url: object, extra_types: frozenset[str] = frozenset()
    ) -> tuple[int, str, str, bytes]:
        path = getattr(url, "path", "")
        requested_paths.append(path)
        if path == "/robots.txt":
            return 200, "", "text/plain", b"User-agent: *\nDisallow: /\nCrawl-delay: 600\n"
        return 200, "", "application/json", b"[]"

    monkeypatch.setattr(http, "_request", request)
    reader = SourceReader("https://api.example.org/")
    assert reader("https://api.example.org/v2/matches").raw == b"[]"
    assert reader("https://api.example.org/private/x").raw == b"[]"
    assert "/robots.txt" not in requested_paths


def test_transient_retries_and_failures_share_the_request_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses = iter((503, 200))
    monkeypatch.setattr(http, "_MAX_REQUESTS", 2)
    monkeypatch.setattr(http, "sleep", lambda _: None)
    monkeypatch.setattr(http, "_request", lambda *_a: (next(statuses), "", "text/plain", b"pick"))
    reader = SourceReader("https://example.org/")
    assert reader("https://example.org/picks").body == "pick"
    assert reader.requests == 2
    with pytest.raises(SourceAccessError, match="request budget"):
        reader("https://example.org/archive")


def test_address_budget_reserves_ipv6_when_many_ipv4_addresses_are_returned() -> None:
    addresses = tuple(f"93.184.215.{index}" for index in range(1, 8))
    assert http._connect_order((*addresses, "2001:db8::1")) == (*addresses[:5], "2001:db8::1")


def test_a_server_that_closes_without_answering_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from http.client import RemoteDisconnected

    closed = [True]
    waits: list[float] = []

    def request(
        url: object, extra_types: frozenset[str] = frozenset()
    ) -> tuple[int, str, str, bytes]:
        if closed.pop() if closed else False:
            raise RemoteDisconnected("Remote end closed connection without response")
        return 200, "", "application/json", b"[]"

    monkeypatch.setattr(http, "_request", request)
    monkeypatch.setattr(http, "sleep", waits.append)
    reader = SourceReader("https://www.example.org/")
    assert reader("https://www.example.org/results/1").raw == b"[]"
    assert len(waits) == 1
