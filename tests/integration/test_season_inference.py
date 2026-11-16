"""Gate 5 phase 1: season inference from a verified competition's dated calendar."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.domain import stable_id
from football.product.operational_provider_sync import OperationalProviderSync
from football.providers.pitchapi import PitchApiFixture
from psycopg import Connection

from tests.integration.test_operational_provider_sync import (
    DATABASE_URL,
    seed_reviewed_operational_fixture,
)


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(DATABASE_URL) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


def _seeded(
    connection: Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, UUID, PitchApiFixture]:
    sync, fixture_id, _, snapshot_id, live, _, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (fixture_id,)
    ).fetchone()[0]
    sync.season_calendar_inference = True
    # A later match of the same verified competition and teams, without a season label,
    # as FotMob and PitchAPI daily listings deliver it.
    later = replace(
        live,
        provider_match_id="m_Later01",
        kickoff_at=live.kickoff_at + timedelta(days=14),
        status="FINISHED",
        provider_status="finished",
        home_score=2,
        away_score=1,
        observed_at=live.observed_at + timedelta(days=14, hours=3),
    )
    return sync, competition, snapshot_id, later


def _date_season(connection: Connection[Any], season: UUID, start: date, end: date) -> None:
    connection.execute(
        "UPDATE football.seasons SET start_date=%s,end_date=%s WHERE id=%s", (start, end, season)
    )


def _add_season(
    connection: Connection[Any], competition: UUID, label: str, start: date, end: date
) -> None:
    connection.execute(
        "INSERT INTO football.seasons (id,competition_id,start_date,end_date) "
        "VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET start_date=EXCLUDED.start_date,"
        "end_date=EXCLUDED.end_date",
        (stable_id("season", competition, label), competition, start, end),
    )


def _latest_decision(connection: Connection[Any], match_id: str) -> tuple[Any, ...]:
    return connection.execute(
        """SELECT disposition,reason,evidence FROM football.product_provider_mapping_decisions
           WHERE provider_code='pitchapi' AND provider_match_id=%s
           ORDER BY created_at DESC LIMIT 1""",
        (match_id,),
    ).fetchone()


def test_one_dated_covering_season_creates_a_verified_fixture(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))

    fixture_id = sync._create_provider_scoped_fixture(later, snapshot_id)

    assert fixture_id is not None
    assert connection.execute(
        "SELECT identity_status FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == ("VERIFIED",)
    assert connection.execute(
        "SELECT season_id FROM football.matches WHERE id=%s", (fixture_id,)
    ).fetchone() == (stable_id("season", competition, "2026"),)
    disposition, reason, evidence = _latest_decision(connection, "m_Later01")
    assert (disposition, reason) == ("AUTO_ACCEPTED", "provider-scoped canonical fixture created")
    assert evidence["season_source"] == "VERIFIED_COMPETITION_CALENDAR"
    assert evidence["season_label"] == "2026"


@pytest.mark.parametrize("case", ["overlapping", "undated", "outside"])
def test_no_season_is_inferred_unless_exactly_one_dated_season_covers_kickoff(
    connection: Connection[Any], tmp_path: Path, case: str
) -> None:
    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    if case == "overlapping":
        _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))
        _add_season(connection, competition, "2026/2027", date(2026, 7, 1), date(2027, 6, 30))
    elif case == "undated":
        _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))
        _date_season(connection, stable_id("season", competition, "2026"), None, None)  # type: ignore[arg-type]
    else:
        _add_season(connection, competition, "2025", date(2025, 8, 1), date(2026, 5, 31))

    assert sync._create_provider_scoped_fixture(later, snapshot_id) is None
    disposition, reason, evidence = _latest_decision(connection, "m_Later01")
    assert (disposition, reason) == ("REVIEW_REQUIRED", "provider season label unavailable")
    assert evidence["reason_code"] == "PROVIDER_SEASON_UNAVAILABLE"


def test_inference_is_off_unless_switched_on(connection: Connection[Any], tmp_path: Path) -> None:
    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))
    sync.season_calendar_inference = False
    assert sync._create_provider_scoped_fixture(later, snapshot_id) is None
    assert _latest_decision(connection, "m_Later01")[1] == "provider season label unavailable"


def test_a_provider_season_label_is_never_replaced_by_inference(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))
    fixture_id = sync._create_provider_scoped_fixture(later, snapshot_id, season_label="2026")
    assert fixture_id is not None
    _, _, evidence = _latest_decision(connection, "m_Later01")
    assert evidence["season_source"] == "PROVIDER"
