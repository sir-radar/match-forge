"""Focused tests for domestic team country derivation during operational admission."""

from __future__ import annotations

from football.product.operational_identity import _domestic_team_country


def test_domestic_team_country_accepts_domestic_countries() -> None:
    assert _domestic_team_country("England") == "England"
    assert _domestic_team_country("  Brazil  ") == "Brazil"


def test_domestic_team_country_rejects_international_and_unknown_scopes() -> None:
    for scope in (
        None,
        "",
        "Unknown",
        "World",
        "International",
        "Europe",
        "Asia",
        "North & Central America",
        "UEFA",
    ):
        assert _domestic_team_country(scope) is None
