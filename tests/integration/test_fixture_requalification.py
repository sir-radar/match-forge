from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.api_football import ApiFootballClient, ApiResponse
from football.product.domain import sha256_json, stable_id
from football.product.fixture_reconciliation import reconcile_product_fixtures
from football.product.fixture_requalification import (
    RESOLUTION_VERSION,
    _promote,
    find_candidates,
    requalify_provisional_unlocked,
)
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import _fotmob_season_rows
from football.product.sync import ProductSync
from football.providers.fotmob import FotmobResponse
from psycopg import Connection
from psycopg.pq import TransactionStatus

from tests.integration.test_operational_provider_sync import _seed_schedule_crosswalks
from tests.integration.test_team_identity_correction import isolated_database

KICKOFF = datetime(2021, 3, 6, 15, tzinfo=UTC)
HOME, AWAY = (31001, "Requalify Home"), (31002, "Requalify Away")


def _provisional_fixture(
    connection: Connection[Any],
    tmp_path: Path,
    number: int = 9310001,
    *,
    home: tuple[int, str] = HOME,
    away: tuple[int, str] = AWAY,
    kickoff: datetime = KICKOFF,
    seed_competition: bool = True,
) -> tuple[OperationalProviderSync, UUID]:
    """A single-source FotMob final in a verified competition, admitted before its teams."""
    acquired = kickoff + timedelta(days=2)
    if seed_competition:
        api = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
        api_snapshot = api._record_response(
            "leagues-requalify", ApiResponse("/leagues", acquired, b"{}", (), None)
        )
        api._store_competitions(
            [
                {
                    "league": {"id": 931, "name": "Requalify League", "type": "League"},
                    "country": {"name": "Bulgaria"},
                    "seasons": [{"year": 2020, "current": True}],
                }
            ],
            api_snapshot,
            acquired,
        )
    competition = stable_id("competition", "api_football", "931")
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    payload = {
        "details": {"id": 9931, "name": "Requalify League", "selectedSeason": "2020/2021"},
        "fixtures": {
            "allMatches": [
                {
                    "id": number,
                    "round": "20",
                    "home": {"id": home[0], "name": home[1]},
                    "away": {"id": away[0], "name": away[1]},
                    "status": {
                        "utcTime": kickoff.isoformat(),
                        "started": True,
                        "finished": True,
                        "cancelled": False,
                        "scoreStr": "2 - 1",
                        "reason": {"short": "FT"},
                    },
                }
            ]
        },
    }
    raw = json.dumps(payload).encode()
    response = FotmobResponse("/leagues", acquired, hashlib.sha256(raw).hexdigest(), raw, payload)
    snapshot = fotmob._record_response(f"league-9931-2020/2021-{number}", response)
    (row,) = _fotmob_season_rows(response, "9931", "2020/2021")
    if seed_competition:
        _seed_schedule_crosswalks(connection, snapshot, 9931, competition)
    fixture = fotmob._create_provider_scoped_fixture(row, snapshot, season_label="2020/2021")
    assert fixture == stable_id("provider-scoped-match", "fotmob", str(number))
    fotmob._store_observation(row, snapshot, fixture)
    return fotmob, fixture


def _decide_teams(connection: Connection[Any], fixture: UUID, rule: str) -> None:
    evidence = {"rule": rule}
    connection.execute(
        """UPDATE football.team_identity_admissions a
           SET state='CONFIRMED',decided_at=clock_timestamp(),rule=%s,
               reason='requalification test',evidence=%s::jsonb,evidence_sha256=%s
           FROM football.product_fixtures f
           WHERE f.fixture_id=%s AND a.team_id IN (f.home_team_id,f.away_team_id)
             AND a.state='PROVISIONAL'""",
        (rule, json.dumps(evidence), sha256_json(evidence), fixture),
    )


def _state(connection: Connection[Any], fixture: UUID) -> tuple[Any, ...]:
    row = connection.execute(
        """SELECT f.identity_status,r.resolution_status,r.resolution_version
           FROM football.product_fixtures f
           LEFT JOIN football.fixture_identity_resolutions r
             ON r.member_fixture_id=f.fixture_id AND r.active
           WHERE f.fixture_id=%s""",
        (fixture,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_provisional_fixture_requalifies_once_teams_are_admitted_with_evidence(
    tmp_path: Path,
) -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        _, fixture = _provisional_fixture(connection, tmp_path)
        # Unproven teams keep the fixture provisional.
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert _state(connection, fixture) == ("PROVISIONAL", None, None)

        _decide_teams(connection, fixture, "schedule_corroborated_new_club_v1")
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert _state(connection, fixture) == ("VERIFIED", "UNIQUE", RESOLUTION_VERSION)
        evidence = connection.execute(
            """SELECT evidence_json FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=%s AND active""",
            (fixture,),
        ).fetchone()[0]
        assert evidence["home_team"]["admission_rule"] == "schedule_corroborated_new_club_v1"
        native = evidence["native"]
        assert (native["provider_code"], native["provider_match_id"]) == ("fotmob", "9310001")

        # Idempotent: a promoted fixture is never promoted or recorded again.
        versions = (
            "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s"
        )
        assert connection.execute(versions, (fixture,)).fetchone() == (1,)
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert connection.execute(versions, (fixture,)).fetchone() == (1,)


def test_grandfathered_team_confirmation_is_not_identity_evidence(tmp_path: Path) -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        _, fixture = _provisional_fixture(connection, tmp_path)
        _decide_teams(connection, fixture, "PRE_ADMISSION_LEDGER_V1")
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert _state(connection, fixture) == ("PROVISIONAL", None, None)


@pytest.mark.parametrize("hours", [0, 30])
def test_a_nearby_fixture_of_either_team_blocks_requalification(tmp_path: Path, hours: int) -> None:
    """A second meeting near the kickoff is a duplicate or schedule conflict to settle first."""
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        _, fixture = _provisional_fixture(connection, tmp_path)
        _decide_teams(connection, fixture, "schedule_corroborated_new_club_v1")
        twin = stable_id("requalification-test-twin", hours)
        connection.execute(
            """INSERT INTO football.matches (id,competition_id,season_id)
               SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s""",
            (twin, fixture),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures (
                   fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                   home_score,away_score,forecast_availability,updated_at,identity_status)
               SELECT %s,competition_id,home_team_id,away_team_id,kickoff_at+%s,status,
                      home_score,away_score,forecast_availability,updated_at,'PROVISIONAL'
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (twin, timedelta(hours=hours), fixture),
        )
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert _state(connection, fixture) == ("PROVISIONAL", None, None)


def test_a_same_name_club_in_the_competition_blocks_requalification(tmp_path: Path) -> None:
    """A second club ID with the same name is a duplicate for team reconciliation to settle."""
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        _, fixture = _provisional_fixture(connection, tmp_path)
        _decide_teams(connection, fixture, "schedule_corroborated_new_club_v1")
        _provisional_fixture(
            connection,
            tmp_path,
            9310002,
            home=(31009, HOME[1]),
            away=(31010, "Requalify Third"),
            kickoff=KICKOFF + timedelta(days=60),
            seed_competition=False,
        )
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert _state(connection, fixture) == ("PROVISIONAL", None, None)


def test_scoped_requalification_leaves_neighbouring_fixtures_alone(tmp_path: Path) -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        _, fixture = _provisional_fixture(connection, tmp_path)
        _decide_teams(connection, fixture, "schedule_corroborated_new_club_v1")
        _, neighbour = _provisional_fixture(
            connection,
            tmp_path,
            9310003,
            home=(31011, "Requalify Fourth"),
            away=(31012, "Requalify Fifth"),
            seed_competition=False,
        )
        _decide_teams(connection, neighbour, "schedule_corroborated_new_club_v1")
        reconcile_product_fixtures(connection, fixture_ids=(fixture,))
        assert _state(connection, fixture)[0] == "VERIFIED"
        assert _state(connection, neighbour) == ("PROVISIONAL", None, None)


def test_unlocked_requalification_discovers_without_a_transaction_and_skips_stale_rows(
    tmp_path: Path,
) -> None:
    """Discovery holds no lock; promotion revalidates the row under the lock."""
    with isolated_database() as url, psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            _, fixture = _provisional_fixture(connection, tmp_path)
            _decide_teams(connection, fixture, "schedule_corroborated_new_club_v1")
        (stale,) = find_candidates(connection)
        assert connection.info.transaction_status == TransactionStatus.IDLE

        assert requalify_provisional_unlocked(connection) == [fixture]
        assert _state(connection, fixture) == ("VERIFIED", "UNIQUE", RESOLUTION_VERSION)

        # A row found before another worker resolved the fixture is not promoted again.
        with connection.transaction():
            assert _promote(connection, stale) is False
        assert connection.execute(
            "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s",
            (fixture,),
        ).fetchone() == (1,)
