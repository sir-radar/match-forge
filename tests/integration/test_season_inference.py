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


def _at(later: PitchApiFixture, kickoff: date) -> PitchApiFixture:
    """The same unlabelled match moved to another kickoff date."""
    shift = kickoff - later.kickoff_at.date()
    return replace(
        later,
        kickoff_at=later.kickoff_at + shift,
        observed_at=later.observed_at + shift,
        source_updated_at=(
            later.source_updated_at + shift if later.source_updated_at is not None else None
        ),
    )


# Calendar-year leagues, start-year labels of cross-year leagues and cross-year pairs,
# with kickoffs in both halves of a cross-year season.
@pytest.mark.parametrize(
    ("label", "start", "end", "kickoff"),
    [
        ("2026", date(2026, 2, 1), date(2026, 11, 30), date(2026, 10, 23)),
        ("2026", date(2026, 8, 1), date(2027, 5, 31), date(2027, 3, 12)),
        ("2026/2027", date(2026, 7, 1), date(2027, 6, 30), date(2026, 10, 23)),
        ("2025/2026", date(2025, 7, 1), date(2026, 6, 30), date(2026, 3, 12)),
    ],
)
def test_each_season_label_convention_is_inferred_from_its_dated_calendar(
    connection: Connection[Any], tmp_path: Path, label: str, start: date, end: date, kickoff: date
) -> None:
    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, label, start, end)

    fixture_id = sync._create_provider_scoped_fixture(_at(later, kickoff), snapshot_id)

    assert fixture_id is not None
    assert connection.execute(
        "SELECT season_id FROM football.matches WHERE id=%s", (fixture_id,)
    ).fetchone() == (stable_id("season", competition, label),)
    assert _latest_decision(connection, "m_Later01")[2]["season_label"] == label


def test_an_unrecognised_season_identity_infers_nothing(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, "Apertura 2026", date(2026, 7, 1), date(2026, 12, 15))
    assert sync._verified_calendar_season_label(later) is None
    assert sync._create_provider_scoped_fixture(later, snapshot_id) is None
    assert _latest_decision(connection, "m_Later01")[1] == "provider season label unavailable"


def test_an_inferred_season_is_not_moved_by_a_provider_season_crosswalk(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crosswalk maps provider labels "2026/2027" to "2026"; an inferred label is canonical."""
    from football.product import identity_crosswalks

    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    monkeypatch.setitem(
        identity_crosswalks.OPERATIONAL_COMPETITION_CROSSWALKS,
        ("pitchapi", later.provider_competition_id),
        ("api_football", "0", "Operational", "TST"),
    )
    _add_season(connection, competition, "2026/2027", date(2026, 7, 1), date(2027, 6, 30))

    fixture_id = sync._create_provider_scoped_fixture(later, snapshot_id)

    assert fixture_id is not None
    assert connection.execute(
        "SELECT season_id FROM football.matches WHERE id=%s", (fixture_id,)
    ).fetchone() == (stable_id("season", competition, "2026/2027"),)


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


def test_provisional_fixture_of_the_same_match_resolves_to_the_inferred_verified_fixture(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """The backlog shape: a provisional fixture created before its entities were verified.

    Its later final must publish on a verified fixture, and the provisional fixture must
    stop being served as a separate unplayed match.
    """
    from football.product.fixture_reconciliation import reconcile_product_fixtures
    from football.product.operational_support import SyncCounts

    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))
    scheduled = replace(
        later, status="SCHEDULED", provider_status="scheduled", home_score=None, away_score=None
    )
    # Before verification: the competition was provisional, so the match got a
    # provider-scoped provisional fixture.
    connection.execute(
        "UPDATE football.product_competitions SET metadata_status='PROVISIONAL' "
        "WHERE competition_id=%s",
        (competition,),
    )
    provisional = sync._create_provider_scoped_fixture(scheduled, snapshot_id, season_label="2026")
    assert provisional == stable_id("provider-scoped-match", "pitchapi", "m_Later01")
    assert connection.execute(
        "SELECT identity_status FROM football.product_fixtures WHERE fixture_id=%s",
        (provisional,),
    ).fetchone() == ("PROVISIONAL",)
    connection.execute(
        "UPDATE football.product_competitions SET metadata_status='VERIFIED' "
        "WHERE competition_id=%s",
        (competition,),
    )

    counts = SyncCounts()
    resolved = sync._ingest_observations([later], snapshot_id, counts)
    reconcile_product_fixtures(connection)

    fixture_id = resolved[0][1]
    assert fixture_id is not None and fixture_id != provisional
    assert connection.execute(
        "SELECT identity_status,status,home_score,away_score FROM football.product_fixtures "
        "WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == ("VERIFIED", "FINISHED", 2, 1)
    served = connection.execute(
        "SELECT count(*) FROM football.product_effective_fixtures f WHERE f.fixture_id=%s "
        "AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r "
        "WHERE r.member_fixture_id=f.fixture_id AND r.active "
        "AND r.representative_fixture_id<>r.member_fixture_id)",
        (provisional,),
    ).fetchone()
    assert served == (0,), "the provisional fixture is still served as a separate match"


def test_no_inference_beside_a_verified_twin_under_other_team_ids(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """A duplicate canonical team must go to review, not yield a second verified fixture."""
    from uuid import uuid4

    sync, competition, snapshot_id, later = _seeded(connection, tmp_path)
    _add_season(connection, competition, "2026", date(2026, 8, 1), date(2027, 5, 31))
    twin, home, away = uuid4(), uuid4(), uuid4()
    for team, name in ((home, "Operational Home"), (away, "Operational Away")):
        connection.execute(
            "INSERT INTO football.teams (id,entity_kind) VALUES (%s,'club')", (team,)
        )
        connection.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
            (team, name),
        )
    connection.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (twin, competition, stable_id("season", competition, "2026")),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures (
               fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',now(),'VERIFIED')""",
        (twin, competition, home, away, later.kickoff_at + timedelta(minutes=15)),
    )

    assert sync._verified_calendar_season_label(later) is None
    assert sync._create_provider_scoped_fixture(later, snapshot_id) is None
    assert _latest_decision(connection, "m_Later01")[1] == (
        "nearby verified fixture requires identity reconciliation"
    )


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
