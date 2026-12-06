from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.history.fixture_identity import (
    audit_canonical_history,
    load_canonical_history,
    persist_resolutions,
)
from football.product.api_football import ApiFootballClient, ApiResponse
from football.product.domain import fixture_identity, stable_id
from football.product.fixture_reconciliation import reconcile_product_fixtures
from football.product.fixture_same_event import RESOLUTION_VERSION, reverse
from football.product.football_data_org import FootballDataResponse
from football.product.identity_admission import admit_provider_mappings
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.resolution_cases import case_page
from football.product.sync import ProductSync
from psycopg import Connection

from tests.integration.test_operational_provider_sync import (
    _admit_fotmob_teams,
    admit_fotmob_competition,
    api_football_verified_fixture,
    fotmob_daily,
)
from tests.integration.test_team_identity_correction import isolated_database


@pytest.mark.parametrize(
    ("source_season", "expected_year"),
    [
        ({"startDate": "2025-08-08", "endDate": "2026-05-12"}, 2025),
        ({"startDate": "2026-08-08", "endDate": "2027-05-12"}, 2026),
        (None, None),
        ({}, None),
        ({"startDate": "unknown"}, None),
        ({"startDate": "2025-02-30"}, None),
        ({"startDate": "20250808"}, None),
        ({"startDate": "2025-W32-5"}, None),
        ({"startDate": 2025}, None),
    ],
)
def test_fallback_fixtures_require_exact_source_season(
    tmp_path: Path, source_season: dict[str, Any] | None, expected_year: int | None
) -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        sync = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "model")
        snapshot = sync._record_response(
            "fallback-source-season-competition",
            ApiResponse("/leagues", now, b"{}", (), None),
        )
        sync._store_competitions(
            [
                {
                    "league": {"id": 40, "name": "Championship", "type": "League"},
                    "country": {"name": "England"},
                    "seasons": [{"year": 2026, "current": True}],
                }
            ],
            snapshot,
            now,
        )
        row: dict[str, Any] = {
            "id": 1880090001,
            "competition": {"code": "ELC"},
            "utcDate": f"{expected_year or 2025}-08-09T11:30:00Z",
            "status": "FINISHED",
            "homeTeam": {"id": 1880090002, "name": "Source season home"},
            "awayTeam": {"id": 1880090003, "name": "Source season away"},
            "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 1}},
        }
        if source_season is not None:
            row["season"] = source_season
        fallback_snapshot = sync._record_fallback_response(
            "fallback-source-season-fixture",
            FootballDataResponse("/matches", now, json.dumps({"matches": [row]}).encode(), (row,)),
        )
        if expected_year is None:
            with pytest.raises(ValueError, match="season"):
                sync._store_fallback_fixtures([row], fallback_snapshot, now)
            assert sync._mapped_match_id("football_data_org", str(row["id"])) is None
            return

        competition = stable_id("competition", "api_football", "40")
        expected_season = stable_id("season", competition, expected_year)
        expected_fixture = fixture_identity(
            competition,
            str(expected_year),
            datetime.fromisoformat(row["utcDate"]),
            stable_id("team", "football_data_org", str(row["homeTeam"]["id"])),
            stable_id("team", "football_data_org", str(row["awayTeam"]["id"])),
        )
        assert sync._store_fallback_fixtures([row], fallback_snapshot, now) == (
            1,
            [(40, expected_year)],
        )
        assert connection.execute(
            "SELECT season_id FROM football.matches WHERE id=%s", (expected_fixture,)
        ).fetchone() == (expected_season,)
        assert sync._mapped_match_id("football_data_org", str(row["id"])) == expected_fixture
        assert (
            sync._store_fallback_history([row], competition, expected_year, fallback_snapshot, now)
            == 1
        )
        assert connection.execute(
            "SELECT fixture_id FROM football.product_team_match_history WHERE fixture_id=%s",
            (expected_fixture,),
        ).fetchone() == (expected_fixture,)
        assert (
            sync._store_fallback_history([row], competition, expected_year, fallback_snapshot, now)
            == 0
        )
        connection.execute(
            "UPDATE football.product_competitions SET season_label='2027' WHERE competition_id=%s",
            (competition,),
        )
        assert sync._store_fallback_fixtures([row], fallback_snapshot, now) == (
            1,
            [(40, expected_year)],
        )
        original = connection.execute(
            "SELECT to_jsonb(m),to_jsonb(f) FROM football.matches m "
            "JOIN football.product_fixtures f ON f.fixture_id=m.id WHERE m.id=%s",
            (expected_fixture,),
        ).fetchone()
        changed = deepcopy(row)
        changed["season"]["startDate"] = f"{expected_year - 1}-08-08"
        with pytest.raises(ValueError, match="season.*registered"):
            sync._store_fallback_fixtures([changed], fallback_snapshot, now)
        assert (
            connection.execute(
                "SELECT to_jsonb(m),to_jsonb(f) FROM football.matches m "
                "JOIN football.product_fixtures f ON f.fixture_id=m.id WHERE m.id=%s",
                (expected_fixture,),
            ).fetchone()
            == original
        )


def _resolution_writes(connection: psycopg.Connection[Any]) -> tuple[int, int]:
    row = connection.execute(
        "SELECT n_tup_ins, n_tup_upd FROM pg_stat_xact_user_tables "
        "WHERE schemaname='football' AND relname='fixture_identity_resolutions'"
    ).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize(
    "mismatch",
    [
        None,
        "kickoff",
        "score",
        "team",
        "history",
        "HALF_TIME",
        "INTERRUPTED",
        "SUSPENDED",
        "AWARDED",
    ],
)
def test_explicit_crosswalk_resolves_only_verified_fixture_pairs(
    tmp_path: Path, mismatch: str | None, scoped: bool
) -> None:
    now = datetime(2026, 10, 11, 6, tzinfo=UTC)
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        sync = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "model")
        snapshot = sync._record_response(
            "duplicates-test",
            ApiResponse(
                "/fixtures",
                now,
                json.dumps(
                    {"league": {"id": 39}, "teams": {"home": {"id": 40}, "away": {"id": 50}}}
                ).encode(),
                (),
                None,
            ),
        )
        sync._store_competitions(
            [
                {
                    "league": {"id": 39, "name": "Premier League", "type": "League"},
                    "country": {"name": "England"},
                    "seasons": [{"year": 2026, "current": True}],
                }
            ],
            snapshot,
            now,
        )
        fixture: dict[str, Any] = {
            "fixture": {
                "id": 1557424,
                "date": "2026-10-11T15:30:00+00:00",
                "status": {"short": "NS"},
                "venue": {"name": None},
            },
            "league": {"id": 39, "season": 2026, "country": "England", "round": "1"},
            "teams": {
                "home": {"id": 40, "name": "Liverpool", "logo": None},
                "away": {"id": 50, "name": "Manchester City", "logo": None},
            },
            "goals": {"home": None, "away": None},
        }
        sync._store_fixtures([fixture], snapshot, now)
        response = FootballDataResponse(
            "/matches",
            now,
            json.dumps(
                {
                    "competition": {"code": "PL"},
                    "homeTeam": {"id": 64},
                    "awayTeam": {"id": 999 if mismatch == "team" else 65},
                }
            ).encode(),
            (),
        )
        fallback_snapshot = sync._record_fallback_response("duplicates-fallback-test", response)
        sync._store_fallback_fixtures(
            [
                {
                    "id": 560598,
                    "competition": {"code": "PL"},
                    "season": {"startDate": "2026-08-01", "endDate": "2027-05-31"},
                    "utcDate": fixture["fixture"]["date"],
                    "status": "SCHEDULED",
                    "homeTeam": {"id": 64, "name": "Liverpool FC"},
                    "awayTeam": {
                        "id": 999 if mismatch == "team" else 65,
                        "name": "Manchester City FC",
                    },
                    "score": {"fullTime": {"home": None, "away": None}},
                }
            ],
            fallback_snapshot,
            now - timedelta(days=1),
        )
        admit_provider_mappings(connection, tmp_path, "api_football")
        admit_provider_mappings(connection, tmp_path, "football_data_org")
        with connection.cursor() as cursor:
            if mismatch in ("HALF_TIME", "INTERRUPTED", "SUSPENDED", "AWARDED"):
                cursor.execute(
                    "UPDATE football.product_fixtures SET status = %s WHERE updated_at = %s",
                    (mismatch, now),
                )
            if mismatch == "history":
                cursor.execute(
                    """UPDATE football.product_fixtures SET status = 'FINISHED',
                       home_score = 0, away_score = 0 WHERE updated_at = %s""",
                    (now,),
                )
                cursor.execute(
                    """INSERT INTO football.product_team_match_history (
                       fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                       home_goals,away_goals,source_provider_code,source_snapshot_id)
                       SELECT fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                              0,0,'api_football',%s FROM football.product_fixtures
                       WHERE updated_at = %s""",
                    (snapshot, now),
                )
                persist_resolutions(
                    connection,
                    audit_canonical_history(load_canonical_history(connection)).identities,
                    now,
                )
            if mismatch == "kickoff":
                cursor.execute(
                    """UPDATE football.product_fixtures
                           SET kickoff_at = kickoff_at + interval '1 hour'
                           WHERE updated_at = %s""",
                    (now - timedelta(days=1),),
                )
            if mismatch == "score":
                cursor.execute(
                    """UPDATE football.product_fixtures
                           SET status='LIVE', home_score=1, away_score=0 WHERE updated_at = %s""",
                    (now,),
                )
                cursor.execute(
                    """UPDATE football.product_fixtures
                           SET status='LIVE', home_score=2, away_score=0 WHERE updated_at = %s""",
                    (now - timedelta(days=1),),
                )
        expected = 0 if mismatch in ("kickoff", "score", "team") else 1
        selected = connection.execute(
            "SELECT match_id FROM football.match_provider_mappings m JOIN football.providers p "
            "ON p.id=m.provider_id WHERE p.code='api_football' AND provider_match_id='1557424'"
        ).fetchone()
        assert selected is not None
        scope = (selected[0],) if scoped else None
        assert reconcile_product_fixtures(connection, fixture_ids=scope) == expected
        before_rerun = _resolution_writes(connection)
        assert reconcile_product_fixtures(connection, fixture_ids=scope) == expected
        # A rerun with unchanged evidence writes no resolution row, so its triggers
        # re-queue no settlement, report, history or product-event work.
        assert _resolution_writes(connection) == before_rerun
        persist_resolutions(
            connection,
            audit_canonical_history(load_canonical_history(connection)).identities,
            now,
        )
        with connection.cursor() as cursor:
            active = cursor.execute(
                """SELECT count(*) FROM football.fixture_identity_resolutions
                           WHERE active AND member_fixture_id <> representative_fixture_id
                             AND member_fixture_id IN (
                               SELECT mapping.match_id FROM football.match_provider_mappings mapping
                               JOIN football.providers provider ON provider.id = mapping.provider_id
                               WHERE (provider.code, mapping.provider_match_id) IN (
                                   ('api_football', '1557424'),
                                   ('football_data_org', '560598')) )"""
            ).fetchone()
            rows = cursor.execute(
                """SELECT count(DISTINCT mapping.match_id)
                   FROM football.match_provider_mappings mapping
                   JOIN football.providers provider ON provider.id = mapping.provider_id
                   WHERE (provider.code, mapping.provider_match_id) IN (
                       ('api_football', '1557424'),
                       ('football_data_org', '560598'))"""
            ).fetchone()
            if mismatch == "history":
                assert cursor.execute(
                    """SELECT count(*) FROM football.product_eligible_match_history
                       WHERE source_snapshot_id = %s""",
                    (snapshot,),
                ).fetchone() == (1,)
                assert cursor.execute(
                    """SELECT count(*) FROM football.product_team_match_history
                       WHERE source_snapshot_id = %s""",
                    (snapshot,),
                ).fetchone() == (1,)
        assert active == (expected,)
        assert rows == (2,)


def test_api_history_refresh_uses_current_mapping_after_prospective_correction(
    tmp_path: Path,
) -> None:
    from uuid import uuid4

    now = datetime.now(UTC)
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        sync = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "model")
        fixture = {
            "fixture": {
                "id": 987654321,
                "date": "2024-02-01T15:00:00Z",
                "status": {"short": "FT"},
                "venue": {"name": None},
            },
            "league": {"id": 39, "season": 2023, "country": "England", "name": "Premier League"},
            "teams": {
                "home": {"id": 40, "name": "Liverpool"},
                "away": {"id": 50, "name": "Manchester City"},
            },
            "goals": {"home": 1, "away": 0},
        }
        snapshot = sync._record_response(
            "current-match-mapping-test",
            ApiResponse("/fixtures", now, json.dumps({"response": [fixture]}).encode(), (), None),
        )
        sync._store_competitions(
            [
                {
                    "league": {"id": 39, "name": "Premier League", "type": "League"},
                    "country": {"name": "England"},
                    "seasons": [{"year": 2023, "current": True}],
                }
            ],
            snapshot,
            now,
        )
        sync._store_fixtures([fixture], snapshot, now)
        old = sync._mapped_match_id("api_football", "987654321")
        assert old is not None
        corrected = uuid4()
        connection.execute(
            "INSERT INTO football.matches(id,competition_id,season_id) "
            "SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s",
            (corrected, old),
        )
        connection.execute(
            "INSERT INTO football.product_fixtures "
            "(fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,"
            "home_score,away_score,result_score_basis,forecast_availability,updated_at) "
            "SELECT %s,competition_id,home_team_id,away_team_id,kickoff_at+interval '1 day',"
            "status,home_score,away_score,result_score_basis,forecast_availability,updated_at "
            "FROM football.product_fixtures WHERE fixture_id=%s",
            (corrected, old),
        )
        connection.execute(
            "UPDATE football.match_provider_mappings SET valid_to=clock_timestamp() "
            "WHERE provider_match_id='987654321' AND valid_to IS NULL"
        )
        connection.execute(
            "INSERT INTO football.match_provider_mappings "
            "(match_id,provider_id,provider_match_id,mapping_method,mapping_confidence,"
            "source_snapshot_id,first_seen_at,last_seen_at,valid_from) "
            "SELECT %s,id,'987654321','manual',1,%s,clock_timestamp(),clock_timestamp(),"
            "clock_timestamp() FROM football.providers WHERE code='api_football'",
            (corrected, snapshot),
        )
        assert sync._mapped_match_id("api_football", "987654321") == corrected
        original = connection.execute(
            "SELECT to_jsonb(f) FROM football.product_fixtures f WHERE fixture_id=%s", (old,)
        ).fetchone()
        fixture["fixture"]["date"] = "2024-02-02T15:00:00Z"
        sync._store_history([fixture], snapshot, now)
        assert (
            connection.execute(
                "SELECT to_jsonb(f) FROM football.product_fixtures f WHERE fixture_id=%s", (old,)
            ).fetchone()
            == original
        )
        assert connection.execute(
            "SELECT fixture_id FROM football.product_team_match_history WHERE fixture_id=ANY(%s)",
            ([old, corrected],),
        ).fetchall() == [(corrected,)]


def test_fixture_reconciliation_takes_identity_lock_before_crosswalk_lock() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as owner,
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as contender,
    ):
        owner.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('product-identity-admission',0))"
        )
        contender.execute("SET statement_timeout='5s'")
        contender_pid = contender.info.backend_pid

        def reconcile_then_admit() -> None:
            reconcile_product_fixtures(contender)
            contender.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('product-identity-admission',0))"
            )
            contender.rollback()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(reconcile_then_admit)
            try:
                deadline = monotonic() + 3
                while monotonic() < deadline:
                    waiting = owner.execute(
                        "SELECT wait_event FROM pg_stat_activity WHERE pid=%s", (contender_pid,)
                    ).fetchone()
                    if waiting == ("advisory",):
                        break
                    sleep(0.01)
                else:
                    pytest.fail("reconciliation did not reach its advisory lock")
                assert owner.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtext('product_fixture_crosswalk'))"
                ).fetchone() == (True,)
            finally:
                owner.rollback()
            future.result(timeout=5)


def test_fallback_history_keeps_native_fixture_id_after_kickoff_revision(tmp_path: Path) -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        acquired = datetime(2026, 11, 1, tzinfo=UTC)
        kickoff = datetime(2026, 11, 15, 15, 30, tzinfo=UTC)
        sync = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
        competition_snapshot = sync._record_response(
            "fallback-history-kickoff-competition",
            ApiResponse("/leagues", acquired, b"{}", (), None),
        )
        sync._store_competitions(
            [
                {
                    "league": {"id": 40, "name": "Championship", "type": "League"},
                    "country": {"name": "England"},
                    "seasons": [{"year": 2026, "current": True}],
                }
            ],
            competition_snapshot,
            acquired,
        )
        competition = stable_id("competition", "api_football", "40")
        scheduled = {
            "id": 1880090011,
            "competition": {"code": "ELC"},
            "season": {"startDate": "2026-08-08", "endDate": "2027-05-12"},
            "utcDate": kickoff.isoformat(),
            "status": "SCHEDULED",
            "matchday": 11,
            "homeTeam": {"id": 1880090012, "name": "Rescheduled home"},
            "awayTeam": {"id": 1880090013, "name": "Rescheduled away"},
            "score": {"duration": "REGULAR", "fullTime": {"home": None, "away": None}},
        }
        initial = sync._record_fallback_response(
            "fallback-scheduled",
            FootballDataResponse(
                "/matches", acquired, json.dumps({"matches": [scheduled]}).encode(), (scheduled,)
            ),
        )
        assert sync._store_fallback_fixtures([scheduled], initial, acquired) == (1, [(40, 2026)])
        fixture = sync._mapped_match_id("football_data_org", str(scheduled["id"]))
        assert fixture is not None

        revised = kickoff + timedelta(hours=3)
        result = {
            **scheduled,
            "utcDate": revised.isoformat(),
            "status": "FINISHED",
            "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 1}},
        }
        finished_at = revised + timedelta(hours=2)
        result_snapshot = sync._record_fallback_response(
            "fallback-finished",
            FootballDataResponse(
                "/matches", finished_at, json.dumps({"matches": [result]}).encode(), (result,)
            ),
        )
        assert sync._store_fallback_fixtures([result], result_snapshot, finished_at) == (
            1,
            [(40, 2026)],
        )
        assert (
            sync._store_fallback_history([result], competition, 2026, result_snapshot, finished_at)
            == 1
        )
        assert connection.execute(
            """SELECT h.fixture_id,h.kickoff_at FROM football.product_team_match_history h
               WHERE h.source_snapshot_id=%s""",
            (result_snapshot,),
        ).fetchall() == [(fixture, revised)]

        for offset, stale in enumerate(
            (
                {**scheduled, "utcDate": revised.isoformat()},
                {**result, "score": {"duration": "UNKNOWN", "fullTime": {"home": 2, "away": 1}}},
            ),
            start=1,
        ):
            fetched_at = finished_at + timedelta(hours=offset)
            stale_snapshot = sync._record_fallback_response(
                "fallback-replayed",
                FootballDataResponse(
                    "/matches", fetched_at, json.dumps({"matches": [stale]}).encode(), (stale,)
                ),
            )
            assert sync._store_fallback_fixtures([stale], stale_snapshot, fetched_at) == (
                1,
                [(40, 2026)],
            )
            assert connection.execute(
                """SELECT status,home_score,away_score,result_score_basis
                   FROM football.product_fixtures WHERE fixture_id=%s""",
                (fixture,),
            ).fetchone() == ("FINISHED", 2, 1, "REGULATION_90")


def test_same_provider_native_ids_separate_meetings_but_hold_a_round_reissue(
    tmp_path: Path,
) -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection,
        connection.transaction(force_rollback=True),
    ):
        acquired = datetime(2026, 11, 1, tzinfo=UTC)
        kickoff = datetime(2026, 11, 15, 15, 0, tzinfo=UTC)
        sync = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
        snapshot = sync._record_response(
            "same-provider-native-ids", ApiResponse("/fixtures", acquired, b"{}", (), None)
        )

        def row(native: int, at: datetime, round_name: str | None) -> dict[str, Any]:
            league: dict[str, Any] = {
                "id": 1880090100,
                "name": "Native lane",
                "country": "England",
                "season": 2026,
            }
            if round_name is not None:
                league["round"] = round_name
            return {
                "fixture": {
                    "id": native,
                    "date": at.isoformat(),
                    "status": {"short": "NS"},
                    "venue": {},
                },
                "league": league,
                "teams": {
                    "home": {"id": 1880090101, "name": "Native home"},
                    "away": {"id": 1880090102, "name": "Native away"},
                },
                "goals": {"home": None, "away": None},
            }

        def fixtures() -> set[Any]:
            return {
                found[0]
                for found in connection.execute(
                    """SELECT m.match_id FROM football.match_provider_mappings m
                       JOIN football.providers p ON p.id=m.provider_id AND p.code='api_football'
                       WHERE m.provider_match_id::bigint BETWEEN 1880090110 AND 1880090119
                         AND m.valid_to IS NULL""",
                ).fetchall()
            }

        # A distinct native ID one day later without round evidence is another meeting.
        sync._store_fixtures([row(1880090110, kickoff, None)], snapshot, acquired)
        sync._store_fixtures(
            [row(1880090111, kickoff + timedelta(days=1), None)], snapshot, acquired
        )
        assert len(fixtures()) == 2

        # A new native ID in the same league round at a moved kickoff is held for review.
        sync._store_fixtures(
            [row(1880090112, kickoff + timedelta(days=7), "Regular Season - 12")],
            snapshot,
            acquired,
        )
        sync._store_fixtures(
            [row(1880090113, kickoff + timedelta(days=7, hours=3), "Regular Season - 12")],
            snapshot,
            acquired,
        )
        assert len(fixtures()) == 3
        assert connection.execute(
            """SELECT disposition FROM football.product_provider_mapping_decisions
               WHERE provider_code='api_football' AND provider_match_id='1880090113'""",
        ).fetchall() == [("REVIEW_REQUIRED",)]


# Fixtures split by an unlinked team (ProductFixtureSameEventV1). Replays the
# 19 November 2026 Arsenal W v Lyon W / OL Lyonnes (W) incident: FotMob knew Arsenal W
# through an admitted crosswalk but not OL Lyonnes, so it created its own team and
# fixture next to the verified API-Football fixture.

SPLIT_KICKOFF = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(days=2)
# The shared FotMob payload helper lists Italian leagues, so the competition is Italian.
UWCL = (139, "Serie A Women", "Italy")
ARSENAL, LYON = (1850, "Arsenal W"), (1674, "Lyon W")
BARCELONA, ROMA = (1918, "Barcelona W"), (1892, "Roma W")
FOTMOB_ARSENAL, FOTMOB_OL_LYONNES = (258657, "Arsenal (W)"), (394119, "OL Lyonnes (W)")


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    # Case lists read rows committed before their transaction, so setup commits into
    # a database of its own.
    with isolated_database() as url, psycopg.connect(url) as database_connection:
        yield database_connection


def _serving(connection: Connection[Any], competition: UUID) -> list[UUID]:
    return [
        row[0]
        for row in connection.execute(
            """SELECT fixture_id FROM football.product_serving_fixtures
               WHERE competition_id=%s AND kickoff_at=%s ORDER BY fixture_id""",
            (competition, SPLIT_KICKOFF),
        )
    ]


def _split_fixture(
    connection: Connection[Any],
    tmp_path: Path,
    before_verified: Callable[[UUID], None] | None = None,
) -> tuple[OperationalProviderSync, list[Any], UUID, UUID, UUID, UUID]:
    """FotMob lists the match a day before API-Football does, as on 17 and 18 November.

    ``before_verified`` runs with the FotMob fixture just before API-Football lists it.
    """
    competition, _, _, _ = api_football_verified_fixture(
        connection, tmp_path, UWCL, (BARCELONA, ROMA), 1638001, SPLIT_KICKOFF - timedelta(days=7)
    )
    arsenal = connection.execute(
        """SELECT m.team_id FROM football.team_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id
           WHERE p.code='api_football' AND m.provider_team_id=%s""",
        (str(ARSENAL[0]),),
    ).fetchone()
    # FotMob lists no season; the verified competition's calendar supplies it (Gate 5).
    # Stated here so the test does not depend on the runner's environment.
    fotmob = OperationalProviderSync(
        connection, tmp_path, provider_code="fotmob", season_calendar_inference=True
    )
    rows, snapshot = fotmob_daily(
        fotmob,
        [("Serie A Women", [(6148589, FOTMOB_ARSENAL, FOTMOB_OL_LYONNES)])],
        SPLIT_KICKOFF - timedelta(days=2),
        SPLIT_KICKOFF,
    )
    admit_fotmob_competition(connection, snapshot, "147", competition)
    if arsenal is None:
        _, arsenal_id, _, _ = api_football_verified_fixture(
            connection, tmp_path, UWCL, (ARSENAL, ROMA), 1638002, SPLIT_KICKOFF - timedelta(days=14)
        )
    else:
        arsenal_id = arsenal[0]
    _admit_fotmob_teams(connection, snapshot, (FOTMOB_ARSENAL[0], arsenal_id))
    fotmob._ingest_observations(rows, snapshot, SyncCounts())
    provisional = connection.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id
           WHERE p.code='fotmob' AND m.provider_match_id='6148589' AND m.valid_to IS NULL"""
    ).fetchone()
    assert provisional is not None
    if before_verified is not None:
        before_verified(provisional[0])
    _, _, _, verified = api_football_verified_fixture(
        connection, tmp_path, UWCL, (ARSENAL, LYON), 1638286, SPLIT_KICKOFF
    )
    assert provisional[0] != verified
    # FotMob keeps polling the match; each poll now finds no exact candidate.
    rows, snapshot = fotmob_daily(
        fotmob,
        [("Serie A Women", [(6148589, FOTMOB_ARSENAL, FOTMOB_OL_LYONNES)])],
        SPLIT_KICKOFF - timedelta(days=1),
        SPLIT_KICKOFF,
    )
    fotmob._ingest_observations(rows, snapshot, SyncCounts())
    connection.commit()
    return fotmob, rows, snapshot, competition, verified, provisional[0]


def test_split_team_fixture_resolves_once_and_stays_resolved(
    connection: Connection[Any], tmp_path: Path
) -> None:
    served_before_verified: list[list[UUID]] = []

    def record_served(fixture: UUID) -> None:
        row = connection.execute(
            "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        assert row is not None
        served_before_verified.append(_serving(connection, row[0]))

    fotmob, rows, snapshot, competition, verified, provisional = _split_fixture(
        connection, tmp_path, record_served
    )
    native = "fixture:fotmob:6148589"
    # FotMob's fixture was served alone; API-Football's fixture resolved it in its own
    # commit, so no reader ever saw the match twice (Issue #496).
    assert served_before_verified == [[provisional]]
    assert _serving(connection, competition) == [verified]
    assert connection.execute(
        """SELECT representative_fixture_id,resolution_status,resolution_version,
                  evidence_json->'links'->0->>'home',evidence_json->'links'->0->>'away'
           FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (provisional,),
    ).fetchone() == (verified, "DUPLICATE_RESOLVED", RESOLUTION_VERSION, "IDENTICAL", "SLOT_ONLY")

    # The sync's own reconciliation pass finds nothing left to resolve.
    with connection.transaction():
        reconcile_product_fixtures(connection)
    assert _serving(connection, competition) == [verified]
    # Source rows stay: the provisional fixture, its native mapping and observations.
    assert connection.execute(
        "SELECT identity_status FROM football.product_fixtures WHERE fixture_id=%s",
        (provisional,),
    ).fetchone() == ("PROVISIONAL",)

    # Fixture Review lists neither the native nor the record; History keeps the decisions.
    page = case_page(connection, "fixtures", {})
    keys = {item["case_key"] for item in page["items"]}
    assert native not in keys and f"fixture_record:{provisional}" not in keys
    assert sum(page["counts"].values()) == page["total"]
    closed = case_page(connection, "fixtures", {"status": "RESOLVED"})
    assert native in {item["case_key"] for item in closed["items"]}
    history = case_page(connection, "history", {"case_key": native})
    assert history["total"] >= 1

    # Replaying the provider and the reconciliation creates nothing new.
    writes = connection.execute(
        "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s",
        (provisional,),
    ).fetchone()
    fotmob._ingest_observations(rows, snapshot, SyncCounts())
    with connection.transaction():
        reconcile_product_fixtures(connection)
    assert _serving(connection, competition) == [verified]
    assert (
        connection.execute(
            "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s",
            (provisional,),
        ).fetchone()
        == writes
    )


def test_reversed_decision_is_not_reapplied(connection: Connection[Any], tmp_path: Path) -> None:
    _, _, _, competition, verified, provisional = _split_fixture(connection, tmp_path)
    with connection.transaction():
        reconcile_product_fixtures(connection, fixture_ids=(verified,))
    assert _serving(connection, competition) == [verified]

    assert reverse(connection, [provisional]) == 1
    with connection.transaction():
        reconcile_product_fixtures(connection, fixture_ids=(verified,))
    assert _serving(connection, competition) == sorted([verified, provisional])


def test_differing_teams_that_have_met_are_never_merged(
    connection: Connection[Any], tmp_path: Path
) -> None:
    def earlier_meeting(provisional: UUID) -> None:
        """Lyon W, already known to API-Football, once played OL Lyonnes (W)."""
        _, lyon, _, _ = api_football_verified_fixture(
            connection, tmp_path, UWCL, (LYON, ROMA), 1638003, SPLIT_KICKOFF - timedelta(days=21)
        )
        row = connection.execute(
            """SELECT f.competition_id,f.away_team_id,m.season_id FROM football.product_fixtures f
               JOIN football.matches m ON m.id=f.fixture_id WHERE f.fixture_id=%s""",
            (provisional,),
        ).fetchone()
        assert row is not None
        competition, ol_lyonnes, season = row
        earlier = UUID(int=372)
        connection.execute(
            "INSERT INTO football.matches(id,competition_id,season_id) VALUES (%s,%s,%s)",
            (earlier, competition, season),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures
                   (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                    forecast_availability,updated_at,identity_status)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp(),
                       'VERIFIED')""",
            (earlier, competition, lyon, ol_lyonnes, SPLIT_KICKOFF - timedelta(days=30)),
        )

    _, _, _, competition, verified, provisional = _split_fixture(
        connection, tmp_path, earlier_meeting
    )
    assert _serving(connection, competition) == sorted([verified, provisional])
    with connection.transaction():
        reconcile_product_fixtures(connection, fixture_ids=(verified,))
    assert _serving(connection, competition) == sorted([verified, provisional])
