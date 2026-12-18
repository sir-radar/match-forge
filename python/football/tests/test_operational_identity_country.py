"""Focused tests for competition/team geography and root resolution during admission."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from football.product.historical_backfill import HistoricalBackfillStore, HistoricalMatch
from football.product.operational_identity import _domestic_team_country
from football.product.operational_provider_sync import OperationalProviderSync
from football.providers.pitchapi import PitchApiFixture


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


@pytest.mark.parametrize(
    ("scope", "comp_name", "expected_country", "expected_continent"),
    [
        ("Saudi Arabia", "Super Cup", "Saudi Arabia", "Asia"),
        ("International", "World Cup", "International", "World"),
    ],
)
def test_provider_scoped_fixture_populates_country_and_continent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    comp_name: str,
    expected_country: str,
    expected_continent: str,
) -> None:
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = None
    connection.execute.return_value.fetchone.return_value = None

    sync = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    sync._geographic_scopes = {"10074": scope}
    monkeypatch.setattr(sync, "_load_geographic_scopes", lambda: None)
    monkeypatch.setattr(
        sync, "_maybe_retarget_verified_competition", lambda _r, _n, cid, m: (cid, m)
    )
    monkeypatch.setattr(sync, "_mapped_or_scoped_team", lambda _tid: uuid4())
    monkeypatch.setattr(sync, "_fixture_identity_is_verified", lambda *_a: False)
    monkeypatch.setattr(sync, "_persist_deterministic_mapping", lambda *_a, **_kw: None)
    monkeypatch.setattr(sync, "_store_observation", lambda *_a: None)
    monkeypatch.setattr("football.product.operational_identity.deleted_fixture", lambda *_a: None)

    row = PitchApiFixture(
        provider_match_id="m_10074",
        provider_competition_id="10074",
        provider_home_team_id="t_h",
        provider_away_team_id="t_a",
        home_team_name="Home",
        away_team_name="Away",
        kickoff_at=datetime(2026, 12, 18, 12, tzinfo=UTC),
        status="SCHEDULED",
        provider_status="scheduled",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=datetime(2026, 12, 18, 11, tzinfo=UTC),
        provider_competition_name=comp_name,
    )
    sync._create_provider_scoped_fixture(row, uuid4(), season_label="2026")

    comp_inserts = [
        call.args
        for call in cursor.execute.call_args_list
        if "INSERT INTO football.product_competitions" in call.args[0]
    ]
    assert len(comp_inserts) == 1
    params = comp_inserts[0][1]
    assert params[2] == expected_country
    assert params[3] == expected_continent


@pytest.mark.parametrize("root_available", [True, False])
def test_historical_backfill_competition_id_uses_product_competition_root(
    root_available: bool,
) -> None:
    root_id = uuid4()
    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = (root_available,)
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (root_id,)

    backfill = HistoricalBackfillStore(
        connection,
        provider_code="api_football",
        provider_name="API-Football",
        parser_version="1.0",
    )
    match = HistoricalMatch(
        provider_match_id="m1",
        provider_competition_id="39",
        competition_name="Premier League",
        country="England",
        division=1,
        season="2024",
        home_team_id="t1",
        home_team_name="Arsenal",
        away_team_id="t2",
        away_team_name="Wolves",
        kickoff_at=datetime(2024, 8, 16, 19, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=2,
        away_goals=0,
        source_path="test.csv",
    )

    resolved, created = backfill._competition_id(
        match, uuid4(), datetime(2024, 8, 17, 0, tzinfo=UTC)
    )
    assert resolved == root_id
    assert created is False
    sql_executed = cursor.execute.call_args.args[0]
    if root_available:
        assert "football.product_competition_root(mapping.competition_id)" in sql_executed
    else:
        assert "SELECT mapping.competition_id" in sql_executed
