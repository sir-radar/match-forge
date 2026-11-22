"""The bounded HTTPS reader reports socket failures per URL instead of raising them."""

from __future__ import annotations

import errno
import socket

import pytest
from football.product import external_source_http as http
from football.product.external_source_http import SourceAccessError, SourceReader


@pytest.mark.parametrize(
    "failure",
    [
        OSError(errno.EHOSTUNREACH, "No route to host"),
        ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
        TimeoutError("timed out"),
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


def test_ipv4_is_tried_first_and_an_unreachable_address_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addresses = ("2001:db8::1", "93.184.215.14", "2001:db8::2", "93.184.215.15")
    assert http._connect_order(addresses) == ("93.184.215.14", "93.184.215.15", "2001:db8::1")
    tried: list[str] = []

    def create_connection(target: tuple[str, int], _timeout: float) -> object:
        tried.append(target[0])
        raise OSError(errno.EHOSTUNREACH, "No route to host")

    monkeypatch.setattr(socket, "create_connection", create_connection)
    with pytest.raises(OSError):
        http._PinnedHTTPS("example.org", addresses).connect()
    assert tried == ["93.184.215.14", "93.184.215.15", "2001:db8::1"]
