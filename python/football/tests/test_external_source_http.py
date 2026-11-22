"""The bounded HTTPS reader reports socket failures per URL instead of raising them."""

from __future__ import annotations

import errno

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
