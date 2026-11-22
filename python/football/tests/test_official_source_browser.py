"""Limits of the headless rendering fallback (no browser is started here)."""

from __future__ import annotations

from pathlib import Path

import pytest
from football.product import external_source_http
from football.product import official_source_browser as browser
from football.product.external_source_http import SourceAccessError


def test_only_one_page_renders_at_a_time(tmp_path: Path) -> None:
    lock = tmp_path / "browser.lock"
    with (
        browser._exclusive(lock, wait=1),
        pytest.raises(SourceAccessError) as busy,
        browser._exclusive(lock, wait=0),
    ):
        pass
    assert busy.value.code == "BROWSER_BUSY"
    with browser._exclusive(lock, wait=0):
        pass


def test_requests_must_be_https_to_public_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    resolved = {"api.example.org": ("93.184.215.14",)}

    def addresses(host: str) -> tuple[str, ...]:
        if host not in resolved:
            raise SourceAccessError("RESTRICTED_DESTINATION", "private")
        return resolved[host]

    monkeypatch.setattr(external_source_http, "_addresses", addresses)
    public = browser._PublicHosts()
    assert public("https://api.example.org/v1/matches")
    assert not public("http://api.example.org/v1/matches")
    assert not public("https://intranet.local/admin")
