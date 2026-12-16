from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.api_football import (
    ApiFootballClient,
    ApiFootballError,
    ApiResponse,
    PostgresApiFootballBudget,
)
from football.product.competition_geography import refresh_competition_geography
from football.product.domain import fixture_identity, sha256_json, stable_id
from football.product.fixture_reconciliation import reconcile_product_fixtures
from football.product.historical_backfill import HistoricalBackfillStore, HistoricalMatch
from football.product.history_corrections import correct_stale_history
from football.product.history_coverage import history_coverage
from football.product.identity_admission import admit_provider_mappings
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts, _fotmob_season_rows
from football.product.provider_history_scopes import claim_scope, enqueue_seasons
from football.product.resolution_guidance import native_fixture_guidance
from football.product.result_quarantine import preview, reconcile
from football.product.result_supersession import supersede_provider_finals
from football.product.sync import ProductSync
from football.providers.fotmob import FotmobResponse, normalize_daily_matches
from football.providers.pitchapi import PitchApiFixture, PitchApiResponse
from psycopg import Connection
from psycopg.errors import (
    ForeignKeyViolation,
    ObjectNotInPrerequisiteState,
    UniqueViolation,
)
from psycopg.types.json import Jsonb

from tests.integration.historical_source_fixture import test_snapshot as _test_snapshot

DATABASE_URL = os.environ["TEST_DATABASE_URL"]


def geography_fixture(
    connection: Connection[Any],
    root: Path,
    provider: str,
    country: str,
    team_names: tuple[str, str] = ("Geography Home", "Geography Away"),
) -> tuple[UUID | None, UUID]:
    sync = OperationalProviderSync(connection, root, provider_code=provider)
    league_id = "530" if provider == "fotmob" else "l_Geo001"
    payload = (
        {"leagues": [{"id": int(league_id), "ccode": country}]}
        if provider == "fotmob"
        else {"data": {"leagues": [{"id": league_id, "country_code": country}]}}
    )
    raw = json.dumps(payload).encode()
    now = datetime(2026, 10, 1, tzinfo=UTC)
    snapshot = sync._record_response(
        "fixtures-2026-10-14" if provider == "fotmob" else "league-catalogue",
        PitchApiResponse("test", now, hashlib.sha256(raw).hexdigest(), raw, {}),
    )
    row = PitchApiFixture(
        provider_match_id="m_Geo001",
        provider_competition_id=league_id,
        provider_home_team_id="t_Geo001",
        provider_away_team_id="t_Geo002",
        home_team_name=team_names[0],
        away_team_name=team_names[1],
        kickoff_at=now + timedelta(days=1),
        status="SCHEDULED",
        provider_status="scheduled",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=now,
        provider_competition_name="Geography League",
    )
    fixture = sync._create_provider_scoped_fixture(row, snapshot, season_label="2026")
    if fixture is None:
        assert country == "XXX"
        assert connection.execute(
            "SELECT reason FROM football.product_provider_mapping_decisions "
            "WHERE source_snapshot_id=%s ORDER BY created_at DESC LIMIT 1",
            (snapshot,),
        ).fetchone() == ("CANONICAL_FIXTURE_GEOGRAPHY_REQUIRED",)
        return None, snapshot
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()[0]
    return competition, snapshot


@pytest.mark.parametrize(
    ("names", "aliases", "missing_aliases"),
    [(("نادي الرياض", "FC"), 0, 2), (("AFC", "Geography Away"), 1, 1)],
)
def test_names_without_search_alias_do_not_abort_native_identity_storage(
    connection: Connection[Any],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    names: tuple[str, str],
    aliases: int,
    missing_aliases: int,
) -> None:
    competition, _ = geography_fixture(connection, tmp_path, "pitchapi", "MAR", names)
    assert competition is not None
    fixture = connection.execute(
        "SELECT fixture_id,home_team_id,away_team_id FROM football.product_fixtures "
        "WHERE competition_id=%s",
        (competition,),
    ).fetchone()
    assert fixture is not None
    fixture_id, home_id, away_id = fixture
    assert {
        row[0]
        for row in connection.execute(
            "SELECT name FROM football.product_teams WHERE team_id=ANY(%s)",
            ([home_id, away_id],),
        )
    } == set(names)
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_aliases WHERE team_id=ANY(%s)",
        ([home_id, away_id],),
    ).fetchone() == (aliases,)
    assert connection.execute(
        "SELECT identity_status FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == ("PROVISIONAL",)
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == (0,)
    assert caplog.text.count("search alias unavailable") == missing_aliases
    assert geography_fixture(connection, tmp_path, "pitchapi", "MAR", names)[0] == competition
    assert (
        connection.execute(
            "SELECT fixture_id,home_team_id,away_team_id FROM football.product_fixtures "
            "WHERE competition_id=%s",
            (competition,),
        ).fetchone()
        == fixture
    )
    assert connection.execute(
        "SELECT count(*) FROM football.match_provider_mappings m "
        "JOIN football.providers p ON p.id=m.provider_id "
        "WHERE p.code='pitchapi' AND m.provider_match_id='m_Geo001' "
        "AND m.valid_to IS NULL AND m.match_id=%s",
        (fixture_id,),
    ).fetchone() == (1,)


@pytest.mark.parametrize(
    "provider,code,country,continent",
    [
        ("fotmob", "MAR", "Morocco", "Africa"),
        ("fotmob", "IRN", "Iran", "Asia"),
        ("fotmob", "INT", "International", "World"),
        ("pitchapi", "USA", "USA", "North/Central America"),
    ],
)
def test_geography_replay_preserves_identity_and_is_idempotent(
    connection: Connection[Any],
    tmp_path: Path,
    provider: str,
    code: str,
    country: str,
    continent: str,
) -> None:
    competition, snapshot = geography_fixture(connection, tmp_path, provider, code)
    assert competition is not None
    before = connection.execute("SELECT to_jsonb(f) FROM football.product_fixtures f").fetchall()
    admissions = connection.execute(
        "SELECT count(*) FROM football.product_identity_admissions"
    ).fetchone()
    report = refresh_competition_geography(connection, tmp_path, provider)
    assert report["updated"] == [
        {
            "competition_id": str(competition),
            "country": country,
            "continent": continent,
            "source_snapshots": [str(snapshot)],
        }
    ]
    assert connection.execute(
        "SELECT country,continent,metadata_status,competition_type "
        "FROM football.product_competitions WHERE competition_id=%s",
        (competition,),
    ).fetchone() == (country, continent, "PROVISIONAL", "UNKNOWN")
    assert (
        connection.execute("SELECT to_jsonb(f) FROM football.product_fixtures f").fetchall()
        == before
    )
    assert (
        connection.execute("SELECT count(*) FROM football.product_identity_admissions").fetchone()
        == admissions
    )
    assert refresh_competition_geography(connection, tmp_path, provider)["updated"] == []


def test_conflicting_competition_geography_is_a_review_decision_not_a_run_failure(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """Provider and canonical geography disagree (PitchAPI, 271 failed runs to 5 Dec):
    the fixture is still refused, the conflict is recorded for review, and nothing raises."""
    competition, snapshot = geography_fixture(connection, tmp_path, "pitchapi", "MAR")
    assert competition is not None
    connection.execute(
        "UPDATE football.product_competitions SET geographic_scope='Spain' WHERE competition_id=%s",
        (competition,),
    )
    fixtures = connection.execute("SELECT count(*) FROM football.product_fixtures").fetchone()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    now = datetime(2026, 10, 1, tzinfo=UTC)
    row = PitchApiFixture(
        provider_match_id="m_Geo002",
        provider_competition_id="l_Geo001",
        provider_home_team_id="t_Geo003",
        provider_away_team_id="t_Geo004",
        home_team_name="Conflict Home",
        away_team_name="Conflict Away",
        kickoff_at=now + timedelta(days=2),
        status="SCHEDULED",
        provider_status="scheduled",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=now,
        provider_competition_name="Geography League",
    )
    assert sync._create_provider_scoped_fixture(row, snapshot, season_label="2026") is None
    count = connection.execute("SELECT count(*) FROM football.product_fixtures").fetchone()
    assert count == fixtures
    assert connection.execute(
        "SELECT disposition, reason, evidence->>'canonical_scope' "
        "FROM football.product_provider_mapping_decisions WHERE provider_match_id='m_Geo002'"
    ).fetchall() == [("REVIEW_REQUIRED", "CONFLICTING_COMPETITION_GEOGRAPHY", "Spain")]


@pytest.mark.parametrize(
    "case", ["unknown", "tampered", "conflicting", "verified", "future", "wrong_id"]
)
def test_geography_fails_closed_and_preserves_verified_metadata(
    connection: Connection[Any], tmp_path: Path, case: str
) -> None:
    competition, snapshot = geography_fixture(
        connection, tmp_path, "fotmob", "XXX" if case == "unknown" else "MAR"
    )
    if case == "unknown":
        assert competition is None
        assert connection.execute("SELECT count(*) FROM football.product_fixtures").fetchone() == (
            0,
        )
        return
    assert competition is not None
    if case == "tampered":
        path = connection.execute(
            "SELECT manifest_path FROM football.source_snapshots WHERE id=%s", (snapshot,)
        ).fetchone()[0]
        (tmp_path / path).write_bytes(b"tampered")
    elif case == "conflicting":
        sync = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
        raw = b'{"details":{"id":530,"country":"ENG"}}'
        sync._record_response(
            "league-catalogue-530",
            PitchApiResponse(
                "test", datetime(2026, 10, 2, tzinfo=UTC), hashlib.sha256(raw).hexdigest(), raw, {}
            ),
        )
    elif case == "verified":
        connection.execute(
            "UPDATE football.product_competitions SET metadata_status='VERIFIED',"
            "country='Existing',continent='Existing' WHERE competition_id=%s",
            (competition,),
        )
    elif case == "future":
        connection.execute(
            "UPDATE football.source_snapshots SET acquired_at=now()+interval '1 day' WHERE id=%s",
            (snapshot,),
        )
    elif case == "wrong_id":
        connection.execute(
            "UPDATE football.competition_provider_mappings SET provider_competition_id='999' "
            "WHERE competition_id=%s",
            (competition,),
        )
    report = refresh_competition_geography(connection, tmp_path, "fotmob")
    assert report["updated"] == []
    assert connection.execute(
        "SELECT country FROM football.product_competitions WHERE competition_id=%s", (competition,)
    ).fetchone()[0] == ("Existing" if case == "verified" else "Unknown")
    if case == "tampered":
        assert report["invalid_snapshots"] == [str(snapshot)]
    if case == "conflicting":
        assert report["conflicting"] == ["530"]


def test_provider_history_scopes_are_idempotent_fair_and_resumable(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as database:
        sync = OperationalProviderSync(database, tmp_path, provider_code="pitchapi")
        league = "l_Job001"
        try:
            enqueue_seasons(sync, league, ["2025/2026", "2024/2025"])
            enqueue_seasons(sync, league, ["2025/2026", "2024/2025"])
            database.commit()
            assert claim_scope(sync, league, None) == (league, "2025/2026")
            assert claim_scope(sync, league, None) == (league, "2024/2025")
            assert claim_scope(sync, league, None) is None
            database.execute(
                """UPDATE football.product_provider_history_scopes
                   SET claimed_at = now() - interval '31 minutes'
                   WHERE provider_code = 'pitchapi' AND provider_competition_id = %s""",
                (league,),
            )
            database.commit()
            # Legacy detail alone cannot expire an authoritative shared lease.
            assert claim_scope(sync, league, None) is None
            database.execute(
                """UPDATE football.work_items SET
                   heartbeat_at=clock_timestamp()-interval '32 minutes',
                   lease_until=clock_timestamp()-interval '1 minute'
                   WHERE work_id IN (SELECT work_id
                       FROM football.product_provider_scope_work
                       WHERE provider_code='pitchapi' AND provider_competition_id=%s)""",
                (league,),
            )
            database.commit()
            assert claim_scope(sync, league, None) == (league, "2025/2026")
        finally:
            database.rollback()
            database.execute(
                """DELETE FROM football.product_provider_history_scopes
                   WHERE provider_code = 'pitchapi' AND provider_competition_id = %s""",
                (league,),
            )
            database.commit()


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(DATABASE_URL) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


def seed_reviewed_operational_fixture(
    connection: Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, UUID, UUID, PitchApiFixture, datetime, datetime]:
    kickoff = datetime(2026, 10, 9, 18, tzinfo=UTC)
    acquired = kickoff + timedelta(hours=3)
    history = HistoricalBackfillStore(
        connection, "openfootball", "OpenFootball", "operational-sync-test-v1"
    )
    history_snapshot = _test_snapshot(
        history,
        tmp_path,
        source_identity="test/operational-sync",
        source_revision="d" * 40,
        acquired_at=acquired,
        manifest_path="2026/test.operational.json",
        payload=(
            b'{"matches":[{"date":"2026-10-09","team1":"Operational Home",'
            b'"team2":"Operational Away","score":{"ft":[0,0]}}]}'
        ),
    )
    source_match = HistoricalMatch(
        provider_match_id="2026/test.operational#1",
        provider_competition_id="test.operational",
        competition_name="Operational Test League",
        country="World",
        division=1,
        season="2026",
        home_team_id="Operational Home",
        home_team_name="Operational Home",
        away_team_id="Operational Away",
        away_team_name="Operational Away",
        kickoff_at=kickoff,
        kickoff_precision="EXACT",
        home_goals=0,
        away_goals=0,
        source_path="2026/test.operational.json",
    )
    assert history.import_match(source_match, history_snapshot, acquired) == "inserted"
    admit_provider_mappings(connection, tmp_path, "openfootball")
    with connection.cursor() as cursor:
        fixture_id = cursor.execute(
            """SELECT mapping.match_id
                 FROM football.match_provider_mappings mapping
                 JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = 'openfootball'
                  AND mapping.provider_match_id = %s""",
            (source_match.provider_match_id,),
        ).fetchone()[0]
        cursor.execute(
            """INSERT INTO football.product_fixtures (
                   fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                   status, home_score, away_score, forecast_availability, updated_at
               )
               SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                      'FINISHED', home_goals, away_goals, 'NOT_ENOUGH_HISTORY', %s
                 FROM football.product_team_match_history WHERE fixture_id = %s
               ON CONFLICT (fixture_id) DO NOTHING""",
            (acquired, fixture_id),
        )
        cursor.execute(
            """UPDATE football.product_fixtures
                  SET status = 'SCHEDULED', home_score = NULL, away_score = NULL,
                      updated_at = %s
                WHERE fixture_id = %s""",
            (kickoff - timedelta(days=1), fixture_id),
        )

    sync = OperationalProviderSync(
        connection,
        tmp_path,
        provider_code="pitchapi",
        minimum_interval_seconds=0,
    )
    raw = json.dumps(
        {
            "data": {
                "leagues": [
                    {"id": "l_Test01", "country_code": "INT"},
                    {"id": "l_Provisional01", "country_code": "INT"},
                ]
            },
            "matches": [
                {
                    "id": match,
                    "league": {"id": league, "name": "Operational Test League"},
                    "home_team": {"id": home, "name": "Operational Home"},
                    "away_team": {"id": away, "name": "Operational Away"},
                    "time_utc": kickoff.isoformat(),
                    "status": "live",
                    "score_home": 1,
                    "score_away": 0,
                }
                for match, league, home, away in (
                    ("m_Test01", "l_Test01", "t_Home01", "t_Away01"),
                    (
                        "m_Provisional01",
                        "l_Provisional01",
                        "t_ProvisionalHome01",
                        "t_ProvisionalAway01",
                    ),
                )
            ],
        }
    ).encode()
    response = PitchApiResponse(
        path="/v1/date/2026-10-09",
        fetched_at=acquired,
        sha256=hashlib.sha256(raw).hexdigest(),
        raw=raw,
        data={},
    )
    snapshot_id = sync._record_response("fixtures-2026-10-09", response)
    live = PitchApiFixture(
        provider_match_id="m_Test01",
        provider_competition_id="l_Test01",
        provider_home_team_id="t_Home01",
        provider_away_team_id="t_Away01",
        home_team_name="Operational Home",
        away_team_name="Operational Away",
        kickoff_at=kickoff,
        status="LIVE",
        provider_status="1st Half",
        home_score=1,
        away_score=0,
        minute=20,
        added_time=None,
        period="FIRST_HALF",
        source_updated_at=kickoff + timedelta(minutes=20),
        observed_at=kickoff + timedelta(minutes=21),
        provider_competition_name="Operational Test League",
    )

    resolved = sync._resolve_fixture(live, snapshot_id)
    with connection.cursor() as cursor:
        decision = cursor.execute(
            """SELECT reason, evidence
                 FROM football.product_provider_mapping_decisions
                WHERE provider_code = 'pitchapi' AND provider_match_id = 'm_Test01'
                ORDER BY observed_at DESC LIMIT 1"""
        ).fetchone()
    assert resolved is None, decision
    assert decision[0] == "explicit cross-provider evidence required"
    assert sync._store_observation(live, snapshot_id, None)
    original_provisional = sync._create_provider_scoped_fixture(
        live, snapshot_id, season_label="2026"
    )
    assert original_provisional is not None and original_provisional != fixture_id
    with pytest.raises(ValueError, match="verified canonical fixture"):
        sync.apply_reviewed_mapping(live.provider_match_id, original_provisional)
    sync.apply_reviewed_mapping(live.provider_match_id, fixture_id)
    reconcile_product_fixtures(connection)
    assert connection.execute(
        """SELECT representative_fixture_id, resolution_status
           FROM football.fixture_identity_resolutions WHERE member_fixture_id = %s AND active""",
        (original_provisional,),
    ).fetchone() == (fixture_id, "DUPLICATE_RESOLVED")
    assert connection.execute(
        "SELECT count(*) FROM football.product_fixtures WHERE fixture_id = %s",
        (original_provisional,),
    ).fetchone() == (1,)
    assert sync._resolve_fixture(live, snapshot_id) == fixture_id
    return sync, fixture_id, original_provisional, snapshot_id, live, kickoff, acquired


def test_daily_ingestion_reconciles_retained_history_before_insert(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, member_fixture, provisional_fixture, snapshot_id, live, kickoff, acquired = (
        seed_reviewed_operational_fixture(connection, tmp_path)
    )
    target_fixture = uuid4()
    competition_id, home_team_id, away_team_id = connection.execute(
        """SELECT competition_id,home_team_id,away_team_id
             FROM football.product_fixtures WHERE fixture_id=%s""",
        (member_fixture,),
    ).fetchone()
    season_id = connection.execute(
        "SELECT season_id FROM football.matches WHERE id=%s", (member_fixture,)
    ).fetchone()[0]
    connection.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (target_fixture, competition_id, season_id),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures (
               fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
               status,home_score,away_score,forecast_availability,updated_at,
               result_score_basis,identity_status
           ) VALUES (%s,%s,%s,%s,%s,'FINISHED',0,0,'NOT_ENOUGH_HISTORY',%s,
                     'REGULATION_90','VERIFIED')""",
        (
            target_fixture,
            competition_id,
            home_team_id,
            away_team_id,
            kickoff,
            acquired,
        ),
    )
    connection.execute(
        "UPDATE football.product_fixtures SET identity_status='PROVISIONAL' WHERE fixture_id=%s",
        (member_fixture,),
    )
    mapping_switch_at = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    provider_id = connection.execute(
        "SELECT id FROM football.providers WHERE code='pitchapi'"
    ).fetchone()[0]
    assert (
        connection.execute(
            """UPDATE football.match_provider_mappings
              SET valid_to=%s,last_seen_at=GREATEST(last_seen_at,%s)
            WHERE provider_id=%s AND provider_match_id=%s AND valid_to IS NULL""",
            (mapping_switch_at, mapping_switch_at, provider_id, live.provider_match_id),
        ).rowcount
        == 1
    )
    connection.execute(
        """INSERT INTO football.match_provider_mappings (
               match_id,provider_id,provider_match_id,valid_from,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id
           ) VALUES (%s,%s,%s,%s,%s,%s,'explicit_crosswalk',1,%s)""",
        (
            provisional_fixture,
            provider_id,
            live.provider_match_id,
            mapping_switch_at,
            acquired,
            mapping_switch_at,
            snapshot_id,
        ),
    )
    finished = replace(
        live,
        status="FINISHED",
        provider_status="Full Time",
        home_score=0,
        away_score=0,
        minute=90,
        period="FULL_TIME",
        source_updated_at=acquired + timedelta(minutes=1),
        observed_at=acquired + timedelta(minutes=2),
        result_score_basis="REGULATION_90",
    )
    assert sync._store_observation(finished, snapshot_id, member_fixture)
    counts = SyncCounts()

    resolved = sync._ingest_observations([finished], snapshot_id, counts)

    assert resolved == [(finished, target_fixture)]
    assert counts.failed == 0
    assert counts.history_inserted == 1
    assert sync._resolve_fixture(finished, snapshot_id) == target_fixture
    assert connection.execute(
        """SELECT representative_fixture_id,resolution_status
             FROM football.fixture_identity_resolutions
            WHERE member_fixture_id=%s AND active""",
        (member_fixture,),
    ).fetchone() == (target_fixture, "DUPLICATE_RESOLVED")
    assert connection.execute(
        """SELECT representative_fixture_id,resolution_status
             FROM football.fixture_identity_resolutions
            WHERE member_fixture_id=%s AND active""",
        (provisional_fixture,),
    ).fetchone() == (target_fixture, "DUPLICATE_RESOLVED")
    assert connection.execute(
        "SELECT home_goals,away_goals FROM football.product_team_match_history WHERE fixture_id=%s",
        (target_fixture,),
    ).fetchone() == (0, 0)


@pytest.mark.parametrize("history_only", [False, True])
def test_daily_ingestion_keeps_conflicting_match_mapping_for_review(
    connection: Connection[Any], tmp_path: Path, history_only: bool
) -> None:
    sync, fixture_id, _, snapshot_id, live, kickoff, acquired = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    candidate_fixture = uuid4()
    competition_id, home_team_id, away_team_id = connection.execute(
        """SELECT competition_id,home_team_id,away_team_id
             FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    season_id = connection.execute(
        "SELECT season_id FROM football.matches WHERE id=%s", (fixture_id,)
    ).fetchone()[0]
    candidate_kickoff = kickoff + timedelta(hours=2)
    connection.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (candidate_fixture, competition_id, season_id),
    )
    if history_only:
        connection.execute(
            """INSERT INTO football.product_team_match_history (
                   fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                   home_goals,away_goals,source_provider_code,source_snapshot_id
               ) SELECT %s,competition_id,home_team_id,away_team_id,%s,
                        home_goals,away_goals,source_provider_code,source_snapshot_id
               FROM football.product_team_match_history WHERE fixture_id=%s""",
            (candidate_fixture, candidate_kickoff, fixture_id),
        )
        assert connection.execute(
            """SELECT fixture_id FROM football.product_eligible_fixture_history_at(
                   statement_timestamp(),ARRAY[%s]::uuid[])""",
            (candidate_fixture,),
        ).fetchone() == (candidate_fixture,)
    else:
        connection.execute(
            """INSERT INTO football.product_fixtures (
                   fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                   status,forecast_availability,updated_at,result_score_basis,identity_status
               ) VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s,
                        'UNKNOWN','VERIFIED')""",
            (
                candidate_fixture,
                competition_id,
                home_team_id,
                away_team_id,
                candidate_kickoff,
                acquired,
            ),
        )
    moved = replace(
        live,
        kickoff_at=candidate_kickoff,
        status="SCHEDULED",
        provider_status="scheduled",
        home_score=None,
        away_score=None,
        minute=None,
        period=None,
        source_updated_at=None,
        observed_at=acquired + timedelta(minutes=1),
        result_score_basis="UNKNOWN",
    )
    counts = SyncCounts()

    resolved = sync._ingest_observations([moved], snapshot_id, counts)

    assert resolved == [(moved, None)]
    assert counts.failed == 0
    assert counts.unmatched == 1
    assert counts.matched == 0
    assert connection.execute(
        """SELECT match_id FROM football.match_provider_mappings mapping
             JOIN football.providers provider ON provider.id=mapping.provider_id
            WHERE provider.code='pitchapi' AND mapping.provider_match_id=%s
              AND mapping.valid_to IS NULL""",
        (live.provider_match_id,),
    ).fetchone() == (fixture_id,)
    assert connection.execute(
        """SELECT canonical_fixture_id FROM football.product_provider_fixture_observations
            WHERE provider_code='pitchapi' AND provider_match_id=%s
              AND source_snapshot_id=%s ORDER BY observed_at DESC LIMIT 1""",
        (moved.provider_match_id, snapshot_id),
    ).fetchone() == (None,)
    history_snapshot = connection.execute(
        """SELECT source_snapshot_id::text FROM football.product_team_match_history
           WHERE fixture_id=%s""",
        (candidate_fixture,),
    ).fetchone()
    assert connection.execute(
        """SELECT disposition,reason,candidate_fixture_id,evidence->>'candidate_fixture_id',
                  evidence->>'candidate_history_source_snapshot_id'
             FROM football.product_provider_mapping_decisions
            WHERE provider_code='pitchapi' AND provider_match_id=%s
              AND source_snapshot_id=%s ORDER BY observed_at DESC LIMIT 1""",
        (moved.provider_match_id, snapshot_id),
    ).fetchone() == (
        "CONTRADICTORY",
        "existing match mapping conflicts with exact fixture candidate",
        None if history_only else candidate_fixture,
        str(candidate_fixture),
        history_snapshot[0] if history_snapshot else None,
    )
    assert connection.execute(
        "SELECT fixture_id FROM football.product_fixtures WHERE fixture_id=%s", (candidate_fixture,)
    ).fetchone() == (None if history_only else (candidate_fixture,))
    assert sync._resolve_fixture(moved, snapshot_id) is None
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_mapping_decisions
           WHERE provider_code='pitchapi' AND provider_match_id=%s AND source_snapshot_id=%s
             AND disposition='CONTRADICTORY'""",
        (moved.provider_match_id, snapshot_id),
    ).fetchone() == (1,)

    if history_only:
        assert sync._resolve_fixture(moved) is None
        with pytest.raises(ForeignKeyViolation) as error, connection.transaction():
            sync._resolve_fixture(moved, uuid4())
        assert error.value.diag.constraint_name == (
            "product_provider_mapping_decisions_source_snapshot_id_fkey"
        )

        # Name-based matching finds the same history, but a conflicting score
        # must stay unresolved without materializing a review target.
        name_only = replace(
            moved,
            provider_match_id="m_NameOnly",
            provider_competition_id="l_NoMapping",
            status="FINISHED",
            home_score=1,
            away_score=0,
        )
        assert sync._resolve_fixture(name_only, snapshot_id) is None
        decision = connection.execute(
            """SELECT to_jsonb(d) FROM football.product_provider_mapping_decisions d
               WHERE provider_code='pitchapi' AND provider_match_id=%s""",
            (name_only.provider_match_id,),
        ).fetchone()[0]
        assert decision["reason"] == "finished score contradicts canonical result"
        assert decision["candidate_fixture_id"] is None
        assert decision["evidence"]["exact_candidates"] == [str(candidate_fixture)]
        assert decision["evidence"]["candidate_history_source_snapshot_id"] == history_snapshot[0]
        guidance = native_fixture_guidance(
            "fixture",
            {"decision": decision, "observation": {"source_snapshot_id": str(snapshot_id)}},
        )
        assert not any(
            item["action"] == "RESOLVE_DUPLICATE" and item["eligible"]
            for item in guidance["actions"]
        )
        assert (
            connection.execute(
                "SELECT 1 FROM football.product_fixtures WHERE fixture_id=%s", (candidate_fixture,)
            ).fetchone()
            is None
        )


def test_daily_ingestion_continues_when_retained_provisional_context_conflicts(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, provisional_fixture, snapshot_id, live, kickoff, _ = (
        seed_reviewed_operational_fixture(connection, tmp_path)
    )
    connection.execute(
        """UPDATE football.fixture_identity_resolutions SET active=false
            WHERE member_fixture_id=%s AND active""",
        (provisional_fixture,),
    )
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (kickoff + timedelta(hours=2), provisional_fixture),
    )
    counts = SyncCounts()

    resolved = sync._ingest_observations([live], snapshot_id, counts)

    assert resolved == [(live, fixture_id)]
    assert counts.failed == 0
    assert counts.matched == 1
    assert connection.execute(
        """SELECT disposition,reason,candidate_fixture_id,evidence::text
             FROM football.product_provider_mapping_decisions
            WHERE provider_code='pitchapi' AND provider_match_id=%s
              AND source_snapshot_id=%s
              AND disposition='CONTRADICTORY'
            ORDER BY observed_at DESC LIMIT 1""",
        (live.provider_match_id, snapshot_id),
    ).fetchone()[:3] == (
        "CONTRADICTORY",
        "retained fixture member contradicts reviewed context",
        fixture_id,
    )
    assert connection.execute(
        """SELECT count(*) FROM football.fixture_identity_resolutions
            WHERE member_fixture_id=%s AND active""",
        (provisional_fixture,),
    ).fetchone() == (0,)


def test_reconciliation_and_lifecycle_precedence_are_deterministic(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, original_provisional, snapshot_id, live, kickoff, acquired = (
        seed_reviewed_operational_fixture(connection, tmp_path)
    )
    assert sync._update_canonical_fixture(live, fixture_id, snapshot_id) == 0
    assert (
        sync._update_canonical_fixture(
            replace(
                live,
                status="SCHEDULED",
                provider_status="Not Started",
                home_score=None,
                away_score=None,
                minute=None,
                period=None,
                source_updated_at=kickoff - timedelta(minutes=1),
                observed_at=kickoff + timedelta(minutes=22),
            ),
            fixture_id,
            snapshot_id,
        )
        == 0
    )
    half_time = replace(
        live,
        status="HALF_TIME",
        provider_status="Half Time",
        source_updated_at=kickoff + timedelta(minutes=50),
        observed_at=kickoff + timedelta(minutes=51),
        minute=45,
        period="HALF_TIME",
    )
    sync._store_observation(half_time, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(half_time, fixture_id, snapshot_id) == 1
    second_half = replace(
        half_time,
        status="LIVE",
        provider_status="2nd Half",
        source_updated_at=kickoff + timedelta(minutes=51),
        observed_at=kickoff + timedelta(minutes=52),
        minute=46,
        period="SECOND_HALF",
    )
    sync._store_observation(second_half, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(second_half, fixture_id, snapshot_id) == 1
    assert (
        sync._update_canonical_fixture(
            replace(
                half_time,
                home_score=0,
                source_updated_at=kickoff + timedelta(minutes=45),
                observed_at=kickoff + timedelta(minutes=55),
            ),
            fixture_id,
            snapshot_id,
        )
        == 0
    )
    suspended = replace(
        second_half,
        status="SUSPENDED",
        provider_status="Suspended",
        source_updated_at=kickoff + timedelta(minutes=60),
        observed_at=kickoff + timedelta(minutes=61),
    )
    sync._store_observation(suspended, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(suspended, fixture_id, snapshot_id) == 1
    resumed = replace(
        suspended,
        status="LIVE",
        provider_status="Resumed",
        source_updated_at=kickoff + timedelta(minutes=62),
        observed_at=kickoff + timedelta(minutes=63),
        minute=55,
        period="SECOND_HALF",
    )
    sync._store_observation(resumed, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(resumed, fixture_id, snapshot_id) == 1
    finished = replace(
        resumed,
        status="FINISHED",
        provider_status="Finished",
        home_score=2,
        away_score=1,
        minute=None,
        period="FULL_TIME",
        source_updated_at=kickoff + timedelta(hours=2),
        observed_at=kickoff + timedelta(hours=2, minutes=1),
        result_score_basis="REGULATION_90",
    )
    unknown = replace(finished, result_score_basis="UNKNOWN")
    assert sync._store_observation(unknown, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(unknown, fixture_id, snapshot_id) == 1
    extra_time = replace(finished, result_score_basis="EXTRA_TIME")
    assert sync._update_canonical_fixture(extra_time, fixture_id, snapshot_id) == 0
    assert sync._store_observation(finished, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(finished, fixture_id, snapshot_id) == 1
    assert sync._update_canonical_fixture(finished, fixture_id, snapshot_id) == 0
    assert (
        sync._update_canonical_fixture(
            replace(
                finished,
                home_score=3,
                source_updated_at=kickoff + timedelta(hours=2, minutes=5),
                observed_at=kickoff + timedelta(hours=2, minutes=6),
            ),
            fixture_id,
            snapshot_id,
        )
        == 0
    )

    with connection.cursor() as cursor:
        fixture = cursor.execute(
            """SELECT status, home_score, away_score, result_score_basis
                 FROM football.product_fixtures WHERE fixture_id = %s""",
            (fixture_id,),
        ).fetchone()
        mapping_counts = cursor.execute(
            """SELECT count(*), count(*) FILTER (WHERE mapping_method = 'manual')
                 FROM football.match_provider_mappings mapping
                 JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = 'pitchapi' AND provider_match_id = 'm_Test01'"""
        ).fetchone()
        accepted_decisions = cursor.execute(
            """SELECT count(*)
                 FROM football.product_provider_mapping_decisions
                WHERE provider_code = 'pitchapi' AND provider_match_id = 'm_Test01'
                  AND disposition = 'MANUAL_ACCEPTED'"""
        ).fetchone()[0]
        conflicts = cursor.execute(
            """SELECT count(*)
                 FROM football.product_source_result_conflicts
                WHERE canonical_match_id = %s AND incoming_provider_code = 'pitchapi'""",
            (fixture_id,),
        ).fetchone()[0]

    assert fixture == ("FINISHED", 2, 1, "REGULATION_90")
    assert mapping_counts == (2, 1)
    assert accepted_decisions == 1
    assert conflicts == 1

    admitted_at = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    provisional = replace(
        live,
        provider_match_id="m_Provisional01",
        provider_competition_id="l_Provisional01",
        provider_home_team_id="t_ProvisionalHome01",
        provider_away_team_id="t_ProvisionalAway01",
    )
    provisional_fixture_id = sync._create_provider_scoped_fixture(
        provisional, snapshot_id, season_label="2026"
    )
    assert provisional_fixture_id is not None
    assert not sync._store_observation(provisional, snapshot_id, provisional_fixture_id)

    provisional_result = replace(provisional, status="FINISHED", result_score_basis="REGULATION_90")
    assert (
        sync._insert_qualified_history(provisional_result, provisional_fixture_id, snapshot_id) == 1
    )
    with connection.cursor() as cursor:
        assert cursor.execute(
            "SELECT identity_status FROM football.product_fixtures WHERE fixture_id = %s",
            (provisional_fixture_id,),
        ).fetchone() == ("PROVISIONAL",)
        assert cursor.execute(
            "SELECT count(*) FROM football.product_eligible_match_history WHERE fixture_id = %s",
            (provisional_fixture_id,),
        ).fetchone() == (0,)
        assert cursor.execute(
            """SELECT count(*) FROM football.product_eligible_match_history
               WHERE fixture_id = %s AND known_at <= %s""",
            (fixture_id, acquired - timedelta(seconds=1)),
        ).fetchone() == (0,)
        assert cursor.execute(
            """SELECT count(*) FROM football.product_eligible_match_history
               WHERE fixture_id = %s AND known_at <= %s""",
            (fixture_id, acquired),
        ).fetchone() == (0,)
        assert cursor.execute(
            "SELECT count(*) FROM football.product_eligible_history_at(%s) WHERE fixture_id = %s",
            (admitted_at, fixture_id),
        ).fetchone() == (1,)

    canonical_home, canonical_away = connection.execute(
        "SELECT home_team_id, away_team_id FROM football.product_fixtures WHERE fixture_id = %s",
        (fixture_id,),
    ).fetchone()
    product = ProductSync(
        connection, ApiFootballClient("stored-only"), tmp_path, tmp_path / "unused-artifact.json"
    )
    permitted = product._history_before(
        acquired + timedelta(days=1),
        canonical_home,
        canonical_away,
        knowledge_cutoff=admitted_at,
    )
    assert {match.fixture_id for match in permitted} == {fixture_id}
    assert (
        product._history_before(
            acquired + timedelta(days=1),
            canonical_home,
            canonical_away,
            knowledge_cutoff=acquired - timedelta(seconds=1),
        )
        == []
    )

    no_season = sync._create_provider_scoped_fixture(
        replace(
            live,
            provider_match_id="m_Noseas",
            kickoff_at=acquired + timedelta(days=2),
            status="SCHEDULED",
            provider_status="scheduled",
            home_score=None,
            away_score=None,
        ),
        snapshot_id,
    )
    assert no_season is None
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_mapping_decisions
           WHERE provider_code = 'pitchapi' AND provider_match_id = 'm_Noseas'
             AND reason = 'provider season label unavailable'"""
    ).fetchone() == (1,)

    sync.apply_reviewed_mapping(provisional.provider_match_id, fixture_id)

    with connection.cursor() as cursor:
        active_mapping = cursor.execute(
            """SELECT mapping.match_id, mapping.mapping_method
                 FROM football.match_provider_mappings mapping
                 JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = 'pitchapi' AND mapping.provider_match_id = %s
                  AND mapping.valid_to IS NULL""",
            (provisional.provider_match_id,),
        ).fetchone()
        retired_mapping = cursor.execute(
            """SELECT count(*)
                 FROM football.match_provider_mappings mapping
                 JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = 'pitchapi' AND mapping.provider_match_id = %s
                  AND mapping.valid_to IS NOT NULL""",
            (provisional.provider_match_id,),
        ).fetchone()[0]
        observation_fixture = cursor.execute(
            """SELECT canonical_fixture_id
                 FROM football.product_provider_fixture_observations
                WHERE provider_code = 'pitchapi' AND provider_match_id = %s
                ORDER BY observation_id DESC LIMIT 1""",
            (provisional.provider_match_id,),
        ).fetchone()[0]
    assert active_mapping == (fixture_id, "manual")
    assert retired_mapping == 1
    assert observation_fixture == fixture_id
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_fixture_observations
           WHERE provider_code = 'pitchapi' AND provider_match_id = %s
             AND canonical_fixture_id = %s""",
        (provisional.provider_match_id, provisional_fixture_id),
    ).fetchone() == (1,)


def test_live_provider_lanes_do_not_compete_with_history_backfill(
    connection: Connection[Any],
) -> None:
    with connection.cursor() as cursor:
        for sync_type in ("HISTORY_BACKFILL", "FOTMOB_SYNC", "PITCHAPI_SYNC"):
            cursor.execute(
                "INSERT INTO football.product_sync_runs (sync_type, status) VALUES (%s, 'RUNNING')",
                (sync_type,),
            )

    with (
        pytest.raises(UniqueViolation),
        connection.transaction(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            """INSERT INTO football.product_sync_runs (sync_type, status)
               VALUES ('FOTMOB_SYNC', 'QUEUED')"""
        )


def test_api_football_quota_circuit_persists_across_workers() -> None:
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            """DELETE FROM football.provider_request_budgets
                WHERE provider_code = 'api_football' AND window_date = CURRENT_DATE"""
        )
    try:
        reservation = PostgresApiFootballBudget(DATABASE_URL).before_request()
        PostgresApiFootballBudget(DATABASE_URL).record_rejection(
            reservation, "daily request limit reached"
        )

        with pytest.raises(ApiFootballError, match="request suppressed"):
            PostgresApiFootballBudget(DATABASE_URL).before_request()

        with psycopg.connect(DATABASE_URL) as connection:
            assert connection.execute(
                """SELECT requests_used, remaining_requests, exhausted
                     FROM football.provider_request_budgets
                    WHERE provider_code = 'api_football' AND window_date = CURRENT_DATE"""
            ).fetchone() == (1, 0, True)
    finally:
        with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
            connection.execute(
                """DELETE FROM football.provider_request_budgets
                    WHERE provider_code = 'api_football' AND window_date = CURRENT_DATE"""
            )


def test_reviewed_native_season_label_is_exact_and_replay_is_idempotent(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product.domain import stable_id
    from football.product.identity_crosswalks import OPERATIONAL_COMPETITION_CROSSWALKS

    sync, fixture, _, snapshot, row, _, _ = seed_reviewed_operational_fixture(connection, tmp_path)
    competition = connection.execute(
        "SELECT competition_id FROM football.matches WHERE id=%s", (fixture,)
    ).fetchone()[0]
    season = stable_id("season", competition, 2027)
    connection.execute(
        "INSERT INTO football.seasons(id,competition_id) VALUES(%s,%s)", (season, competition)
    )
    connection.execute(
        """INSERT INTO football.season_provider_mappings (
            season_id,provider_id,provider_competition_id,provider_season_id,
            valid_from,first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id
        ) SELECT %s,id,%s,'2026/2027',clock_timestamp(),clock_timestamp(),clock_timestamp(),
            'manual',1,%s FROM football.providers WHERE code='pitchapi'""",
        (season, row.provider_competition_id, snapshot),
    )
    monkeypatch.setitem(
        OPERATIONAL_COMPETITION_CROSSWALKS,
        ("pitchapi", row.provider_competition_id),
        ("api_football", "test", "Test", "INT"),
    )
    before = connection.execute("SELECT count(*) FROM football.seasons").fetchone()
    for _ in range(2):
        sync._set_verified_league_season(row, fixture, "2026/2027")
    assert connection.execute(
        "SELECT season_id FROM football.matches WHERE id=%s", (fixture,)
    ).fetchone() == (season,)
    assert connection.execute("SELECT count(*) FROM football.seasons").fetchone() == before
    with pytest.raises(ValueError, match="explicit provider season correspondence required"):
        sync._set_verified_league_season(row, fixture, "2025/2026")
    assert sync._reviewed_league_season("unreviewed", "2026/2027", competition) is None
    with pytest.raises(ValueError, match="not independently reviewed"):
        sync._reviewed_league_season(row.provider_competition_id, "2026/2027", UUID(int=1))

    for column, value, restored in (
        ("mapping_confidence", 0.5, 1),
        ("mapping_method", "deterministic", "manual"),
    ):
        connection.execute(
            f"UPDATE football.season_provider_mappings SET {column}=%s WHERE season_id=%s",
            (value, season),
        )
        with pytest.raises(ValueError, match="not independently reviewed"):
            sync._set_verified_league_season(row, fixture, "2026/2027")
        connection.execute(
            f"UPDATE football.season_provider_mappings SET {column}=%s WHERE season_id=%s",
            (restored, season),
        )
    connection.execute(
        "UPDATE football.source_snapshots SET status='quarantined' WHERE id=%s", (snapshot,)
    )
    with pytest.raises(ValueError, match="not independently reviewed"):
        sync._set_verified_league_season(row, fixture, "2026/2027")


def test_later_fetch_cannot_erase_a_live_score_with_an_older_or_equal_football_clock(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, _, snapshot_id, live, kickoff, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    old = replace(
        live,
        home_score=0,
        minute=10,
        source_updated_at=None,
        observed_at=kickoff + timedelta(minutes=40),
    )
    sync._store_observation(old, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(old, fixture_id, snapshot_id) == 0
    ambiguous = replace(old, minute=20)
    sync._store_observation(ambiguous, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(ambiguous, fixture_id, snapshot_id) == 0
    forward = replace(old, home_score=2, minute=21)
    sync._store_observation(forward, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(forward, fixture_id, snapshot_id) == 1
    assert connection.execute(
        "SELECT home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == (2, 0)
    assert (
        connection.execute(
            "SELECT count(*) FROM football.product_provider_fixture_observations "
            "WHERE canonical_fixture_id=%s AND home_score=0",
            (fixture_id,),
        ).fetchone()[0]
        >= 2
    )


def test_bound_alternate_provider_can_advance_the_canonical_match_clock(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _, fixture_id, _, snapshot_id, live, kickoff, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    alternate = OperationalProviderSync(
        connection, tmp_path, provider_code="fotmob", minimum_interval_seconds=0
    )
    incoming = replace(
        live,
        provider_match_id="alternate-native-match",
        home_score=2,
        minute=21,
        source_updated_at=None,
        observed_at=kickoff + timedelta(minutes=40),
    )
    alternate._store_observation(incoming, snapshot_id, fixture_id)
    assert alternate._update_canonical_fixture(incoming, fixture_id, snapshot_id) == 1
    stale = replace(incoming, home_score=0, minute=19)
    alternate._store_observation(stale, snapshot_id, fixture_id)
    assert alternate._update_canonical_fixture(stale, fixture_id, snapshot_id) == 0


@pytest.mark.parametrize("arrival", ["fotmob_first", "split", "api_first"])
@pytest.mark.parametrize(
    ("league", "country", "fotmob_league", "fotmob_match", "api_match", "teams", "hour"),
    [
        (
            95,
            "Portugal",
            185,
            5888114,
            1576537,
            ((218, 188163, "Tondela"), (231, 6004, "Farense")),
            11,
        ),
        (
            570,
            "Ghana",
            522,
            5975095,
            1602192,
            ((8079, 186663, "Aduana Stars"), (8099, 289802, "Bechem United")),
            15,
        ),
    ],
)
def test_cross_provider_schedule_revision(
    connection: Connection[Any],
    tmp_path: Path,
    league: int,
    country: str,
    fotmob_league: int,
    fotmob_match: int,
    api_match: int,
    teams: tuple[tuple[int, int, str], tuple[int, int, str]],
    hour: int,
    arrival: str,
) -> None:
    kickoff = datetime(2026, 11, 15, 15, 30, tzinfo=UTC)
    revised = kickoff.replace(hour=hour, minute=0)
    acquired = kickoff - timedelta(days=30)
    league_name = "Segunda Liga" if league == 95 else "Premier League"
    api = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
    api_row = {
        "league": {
            "id": league,
            "name": league_name,
            "country": country,
            "season": 2026,
            "round": "Regular Season - 11",
        },
        "teams": dict(
            zip(("home", "away"), ({"id": t[0], "name": t[2]} for t in teams), strict=True)
        ),
        "fixture": {
            "id": api_match,
            "date": revised.isoformat(),
            "status": {"short": "NS"},
            "venue": {},
        },
        "goals": {"home": None, "away": None},
    }
    api_at = acquired + timedelta(days=20)
    api_snapshot = api._record_response(
        "fixtures-2026-11-15",
        ApiResponse(
            "/fixtures", api_at, json.dumps({"response": [api_row]}).encode(), (api_row,), None
        ),
    )
    api._store_competitions(
        [
            {
                "league": api_row["league"],
                "country": {"name": country},
                "seasons": [{"year": 2026, "current": True}],
            }
        ],
        api_snapshot,
        acquired,
    )
    competition_id = stable_id("competition", "api_football", str(league))
    home_id, away_id = (
        api._team_id({"id": team[0], "name": team[2]}, country, api_snapshot, acquired)
        for team in teams
    )
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    old_match = {
        "id": fotmob_match,
        "round": "11",
        "home": {"id": teams[0][1], "name": teams[0][2]},
        "away": {"id": teams[1][1], "name": teams[1][2]},
        "status": {
            "utcTime": kickoff.isoformat(),
            "started": False,
            "finished": False,
            "cancelled": False,
        },
    }
    old_payload = {
        "details": {"id": fotmob_league, "name": league_name, "selectedSeason": "2026/2027"},
        "fixtures": {"allMatches": [old_match]},
    }
    old_raw = json.dumps(old_payload).encode()
    old_response = FotmobResponse(
        "/leagues", acquired, hashlib.sha256(old_raw).hexdigest(), old_raw, old_payload
    )
    old_snapshot = fotmob._record_response(f"league-{fotmob_league}-2026/2027", old_response)
    (old,) = _fotmob_season_rows(old_response, str(fotmob_league), "2026/2027")
    _seed_schedule_crosswalks(
        connection,
        old_snapshot,
        fotmob_league,
        competition_id,
        (teams[0][1], home_id),
        (teams[1][1], away_id),
    )
    fixture = fixture_identity(competition_id, "2026", kickoff, home_id, away_id)
    registered = fixture
    if arrival == "api_first":
        api._store_fixtures([api_row], api_snapshot, api_at)
        admit_provider_mappings(connection, tmp_path, "api_football")
        assert (
            fotmob._create_provider_scoped_fixture(old, old_snapshot, season_label="2026/2027")
            is None
        )
        registered = None
    else:
        assert (
            fotmob._create_provider_scoped_fixture(old, old_snapshot, season_label="2026/2027")
            == fixture
        )
    fotmob._store_observation(old, old_snapshot, registered)
    assert connection.execute(
        """SELECT kickoff_at, canonical_fixture_id
           FROM football.product_provider_fixture_observations
           WHERE source_snapshot_id=%s AND provider_match_id=%s""",
        (old_snapshot, str(fotmob_match)),
    ).fetchone() == (kickoff, registered)

    survivor = fixture
    if arrival == "split":
        survivor = _seed_split_api_fixture(
            api, api_row, api_snapshot, api_at, competition_id, home_id, away_id, revised
        )
    elif arrival == "api_first":
        survivor = fixture_identity(competition_id, "2026", revised, home_id, away_id)
        assert _serving_schedule(connection, competition_id, home_id, away_id) == [
            (survivor, revised)
        ]
    else:
        api._store_fixtures([api_row], api_snapshot, api_at)
        assert _serving_schedule(connection, competition_id, home_id, away_id) == [
            (fixture, kickoff)
        ]

    revised_match = {
        **old_match,
        "tournamentStage": "11",
        "status": {**old_match["status"], "utcTime": revised.isoformat()},
    }
    payload = {"leagues": [{"id": fotmob_league, "name": league_name, "matches": [revised_match]}]}
    raw = json.dumps(payload).encode()
    response = FotmobResponse(
        "/matches", api_at + timedelta(days=1), hashlib.sha256(raw).hexdigest(), raw, payload
    )
    daily = fotmob._record_response("fixtures-2026-11-15", response)
    (new,) = normalize_daily_matches(response)
    counts = SyncCounts()
    resolved = fotmob._ingest_observations([new], daily, counts)
    if arrival == "split":
        assert resolved == [(new, None)]
        _repair_split_fixture(fotmob, str(fotmob_match), survivor, daily)
        assert connection.execute(
            """SELECT representative_fixture_id,resolution_status
               FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
            (fixture,),
        ).fetchone() == (survivor, "DUPLICATE_RESOLVED")
        assert connection.execute(
            """SELECT m.match_id,m.valid_to IS NULL
               FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE p.code='fotmob' AND m.provider_match_id=%s ORDER BY m.first_seen_at""",
            (str(fotmob_match),),
        ).fetchall() == [(fixture, False), (survivor, True)]
    else:
        assert resolved == [(new, survivor)], counts.to_dict()
        if arrival == "fotmob_first":
            assert fotmob._ingest_observations([old], old_snapshot, SyncCounts()) == [
                (old, fixture)
            ]
    if arrival == "fotmob_first":
        _replay_alternate_old_schedule(api, api_row, kickoff, api_at + timedelta(days=2))
    api._store_fixtures([api_row], api_snapshot, api_at)
    if arrival == "fotmob_first":
        _replay_alternate_old_schedule(api, api_row, kickoff, api_at + timedelta(days=3))
    fotmob._ingest_observations([old], old_snapshot, SyncCounts())
    fotmob._ingest_observations([new], daily, SyncCounts())
    assert api._mapped_match_id("api_football", str(api_match)) == survivor
    assert api._mapped_match_id("fotmob", str(fotmob_match)) == survivor
    assert _serving_schedule(connection, competition_id, home_id, away_id) == [(survivor, revised)]
    assert connection.execute(
        """SELECT DISTINCT kickoff_at FROM football.product_provider_fixture_observations
           WHERE canonical_fixture_id IS NOT DISTINCT FROM %s AND source_snapshot_id=%s""",
        (registered, old_snapshot),
    ).fetchall() == [(kickoff,)]


def _replay_alternate_old_schedule(
    api: ProductSync, row: dict[str, Any], kickoff: datetime, observed: datetime
) -> None:
    old = {**row, "fixture": {**row["fixture"], "date": kickoff.isoformat()}}
    snapshot = api._record_response(
        "later-fetch-of-old-schedule",
        ApiResponse("/fixtures", observed, json.dumps({"response": [old]}).encode(), (old,), None),
    )
    assert api._store_fixtures([old], snapshot, observed) == []


def _serving_schedule(
    connection: Connection[Any], competition: UUID, home: UUID, away: UUID
) -> list[tuple[UUID, datetime]]:
    return connection.execute(
        """SELECT fixture_id,kickoff_at FROM football.product_serving_fixtures
           WHERE competition_id=%s AND home_team_id=%s AND away_team_id=%s""",
        (competition, home, away),
    ).fetchall()


def _seed_split_api_fixture(
    api: ProductSync,
    row: dict[str, Any],
    snapshot: UUID,
    observed: datetime,
    competition: UUID,
    home: UUID,
    away: UUID,
    revised: datetime,
) -> UUID:
    target = fixture_identity(competition, "2026", revised, home, away)
    connection = api.connection
    connection.execute(
        "INSERT INTO football.matches(id,competition_id,season_id) VALUES (%s,%s,%s)",
        (target, competition, stable_id("season", competition, 2026)),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                round_name,forecast_availability,updated_at)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','Regular Season - 11','NOT_ENOUGH_HISTORY',%s)""",
        (target, competition, home, away, revised, observed),
    )
    with connection.cursor() as cursor:
        api._ensure_match_mapping(cursor, target, str(row["fixture"]["id"]), snapshot, observed)
    admit_provider_mappings(connection, api.data_root, "api_football")
    return target


def _repair_split_fixture(
    sync: OperationalProviderSync, native: str, target: UUID, snapshot: UUID
) -> None:
    prepared = sync.preview_reviewed_mapping(native, target, source_snapshot_id=snapshot)
    assert prepared["schedule_move"]["representative_fixture_id"] == str(target)
    sync.apply_reviewed_mapping(native, target, source_snapshot_id=snapshot)
    sync.apply_reviewed_mapping(native, target, source_snapshot_id=snapshot)


def test_schedule_observations_retain_new_kickoff_and_deduplicate_replay(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    observed = datetime(2026, 10, 1, tzinfo=UTC)
    kickoff = observed + timedelta(days=1)
    original = PitchApiFixture(
        provider_match_id="m_KickoffRevision",
        provider_competition_id="l_KickoffRevision",
        provider_home_team_id="t_KickoffHome",
        provider_away_team_id="t_KickoffAway",
        home_team_name="Kickoff Home",
        away_team_name="Kickoff Away",
        kickoff_at=kickoff,
        status="SCHEDULED",
        provider_status="scheduled",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=observed,
        observed_at=observed,
    )

    def snapshot(row: PitchApiFixture) -> UUID:
        payload = {"kickoff_at": row.kickoff_at.isoformat()}
        raw = json.dumps(payload).encode()
        return sync._record_response(
            "test-kickoff-revision",
            PitchApiResponse(
                "/test", row.observed_at, hashlib.sha256(raw).hexdigest(), raw, payload
            ),
        )

    def ingest(row: PitchApiFixture, source_snapshot: UUID) -> int:
        counts = SyncCounts()
        assert sync._ingest_observations([row], source_snapshot, counts, create_missing=False) == [
            (row, None)
        ], counts.to_dict()
        return counts.inserted

    first_snapshot = snapshot(original)
    assert ingest(original, first_snapshot) == 1
    # A previous build uses this exact key and will deduplicate against the row.
    assert connection.execute(
        "SELECT semantic_sha256 FROM football.product_provider_fixture_observations "
        "WHERE source_snapshot_id=%s",
        (first_snapshot,),
    ).fetchone() == ("284525a75e87228232a970465809520301a84c2780fa4d6a52fcb5600f3d4b90",)
    assert ingest(original, first_snapshot) == 0

    revised = replace(
        original,
        kickoff_at=kickoff + timedelta(hours=4),
        observed_at=observed + timedelta(hours=1),
    )
    revised_snapshot = snapshot(revised)
    assert ingest(revised, revised_snapshot) == 1
    replay = replace(
        revised,
        kickoff_at=revised.kickoff_at.astimezone(timezone(timedelta(hours=1))),
        observed_at=revised.observed_at + timedelta(minutes=1),
    )
    replay_snapshot = snapshot(replay)
    assert replay_snapshot != revised_snapshot
    assert ingest(replay, replay_snapshot) == 0
    assert connection.execute(
        """SELECT kickoff_at,source_snapshot_id,observed_at,last_fetched_at
             FROM football.product_provider_fixture_observations
            WHERE provider_code='pitchapi' AND provider_match_id=%s ORDER BY kickoff_at""",
        (original.provider_match_id,),
    ).fetchall() == [
        (original.kickoff_at, first_snapshot, original.observed_at, original.observed_at),
        (revised.kickoff_at, revised_snapshot, revised.observed_at, replay.observed_at),
    ]


@pytest.mark.parametrize("fotmob_final", [(1, 2), (2, 2)])
def test_reviewed_schedule_move_after_the_revised_match_was_played(
    connection: Connection[Any], tmp_path: Path, fotmob_final: tuple[int, int]
) -> None:
    """A calendar-year league whose FotMob daily copy kept its old date until after the final.

    FotMob's daily listings carry no season and label the round "Clausura - Round 21";
    API-Football calls it "Clausura - 21". The served representative already finished.
    """
    kickoff = datetime(2026, 11, 25, tzinfo=UTC)
    revised = datetime(2026, 11, 27, 23, tzinfo=UTC)
    acquired = kickoff - timedelta(days=30)
    teams = ((1180, 49687, "Sportivo Luqueno"), (1181, 6619, "Olimpia"))
    api = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
    api_row = {
        "league": {
            "id": 252,
            "name": "Division Profesional - Clausura",
            "country": "Paraguay",
            "season": 2026,
            "round": "Clausura - 21",
        },
        "teams": dict(
            zip(("home", "away"), ({"id": t[0], "name": t[2]} for t in teams), strict=True)
        ),
        "fixture": {
            "id": 1632072,
            "date": revised.isoformat(),
            "status": {"short": "NS"},
            "venue": {},
        },
        "goals": {"home": None, "away": None},
    }
    api_at = acquired + timedelta(days=20)
    api_snapshot = api._record_response(
        "fixtures-2026-11-27",
        ApiResponse(
            "/fixtures", api_at, json.dumps({"response": [api_row]}).encode(), (api_row,), None
        ),
    )
    api._store_competitions(
        [
            {
                "league": api_row["league"],
                "country": {"name": "Paraguay"},
                "seasons": [{"year": 2026, "current": True}],
            }
        ],
        api_snapshot,
        acquired,
    )
    competition_id = stable_id("competition", "api_football", "252")
    home_id, away_id = (
        api._team_id({"id": team[0], "name": team[2]}, "Paraguay", api_snapshot, acquired)
        for team in teams
    )
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    native = 1000017473

    def daily(when: datetime, observed: datetime, final: tuple[int, int] | None) -> Any:
        match = {
            "id": native,
            "round": "Clausura - Round 21",
            "home": {"id": teams[0][1], "name": teams[0][2]},
            "away": {"id": teams[1][1], "name": teams[1][2]},
            "status": {
                "utcTime": when.isoformat(),
                "started": final is not None,
                "finished": final is not None,
                "cancelled": False,
                **({"scoreStr": f"{final[0]} - {final[1]}"} if final else {}),
            },
        }
        if final is not None:
            match["home"]["score"], match["away"]["score"] = final
        payload = {"leagues": [{"id": 199, "name": "Division Profesional", "matches": [match]}]}
        raw = json.dumps(payload).encode()
        response = FotmobResponse(
            "/matches", observed, hashlib.sha256(raw).hexdigest(), raw, payload
        )
        snapshot = fotmob._record_response(f"fixtures-{when.date().isoformat()}", response)
        (row,) = normalize_daily_matches(response)
        return row, snapshot

    old, old_snapshot = daily(kickoff, acquired, None)
    _seed_schedule_crosswalks(
        connection,
        old_snapshot,
        199,
        competition_id,
        (teams[0][1], home_id),
        (teams[1][1], away_id),
    )
    member = fotmob._create_provider_scoped_fixture(old, old_snapshot, season_label="2026")
    assert member == fixture_identity(competition_id, "2026", kickoff, home_id, away_id)
    fotmob._store_observation(old, old_snapshot, member)

    survivor = _seed_split_api_fixture(
        api, api_row, api_snapshot, api_at, competition_id, home_id, away_id, revised
    )
    connection.execute(
        """UPDATE football.product_fixtures SET status='FINISHED',home_score=1,away_score=2,
                  round_name='Clausura - 21'
           WHERE fixture_id=%s""",
        (survivor,),
    )
    connection.execute(
        """INSERT INTO football.product_team_match_history
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                home_goals,away_goals,source_provider_code,source_snapshot_id,
                source_kickoff_precision)
           VALUES (%s,%s,%s,%s,%s,1,2,'api_football',%s,'EXACT')""",
        (survivor, competition_id, home_id, away_id, revised, api_snapshot),
    )

    played, played_snapshot = daily(revised, revised + timedelta(hours=2), fotmob_final)
    assert played.status == "FINISHED"
    fotmob._ingest_observations([played], played_snapshot, SyncCounts())
    assert sorted(_serving_schedule(connection, competition_id, home_id, away_id)) == sorted(
        [(member, kickoff), (survivor, revised)]
    )

    if fotmob_final != (1, 2):
        with pytest.raises(ValueError, match="contradicts"):
            fotmob.preview_reviewed_mapping(
                str(native), survivor, source_snapshot_id=played_snapshot
            )
        return
    prepared = fotmob.preview_reviewed_mapping(
        str(native), survivor, source_snapshot_id=played_snapshot
    )
    move = prepared["schedule_move"]
    assert (move["member_fixture_id"], move["representative_fixture_id"]) == (
        str(member),
        str(survivor),
    )
    assert move["revision_final_score"] == [1, 2]
    assert move["round_name"] == "Clausura - Round 21"
    fotmob.apply_reviewed_mapping(str(native), survivor, source_snapshot_id=played_snapshot)
    fotmob.apply_reviewed_mapping(str(native), survivor, source_snapshot_id=played_snapshot)
    assert connection.execute(
        """SELECT representative_fixture_id,resolution_status,
                  evidence_json->'schedule_move'->>'previous_kickoff_at'
           FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (member,),
    ).fetchone() == (survivor, "DUPLICATE_RESOLVED", kickoff.isoformat())
    assert api._mapped_match_id("fotmob", str(native)) == survivor
    assert _serving_schedule(connection, competition_id, home_id, away_id) == [(survivor, revised)]
    assert connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (survivor,),
    ).fetchone() == ("FINISHED", 1, 2)


def _seed_schedule_crosswalks(
    connection: Connection[Any],
    snapshot: UUID,
    league: int | str,
    competition: UUID,
    *teams: tuple[int | str, UUID],
    provider_code: str = "fotmob",
) -> None:
    provider, resource, digest, acquired = connection.execute(
        """SELECT s.provider_id,r.id,r.sha256,s.acquired_at FROM football.source_snapshots s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id WHERE s.id=%s""",
        (snapshot,),
    ).fetchone()
    for kind, native, canonical in [
        ("competition", league, competition),
        *(("team", *t) for t in teams),
    ]:
        mapping = connection.execute(
            f"""INSERT INTO football.{kind}_provider_mappings
                   ({kind}_id,provider_id,provider_{kind}_id,first_seen_at,last_seen_at,
                    mapping_method,mapping_confidence,source_snapshot_id)
                 VALUES (%s,%s,%s,%s,%s,'explicit_crosswalk',1,%s) RETURNING id""",
            (canonical, provider, str(native), acquired, acquired, snapshot),
        ).fetchone()[0]
        proof = {
            "source_resource_id": str(resource),
            "sha256": digest,
            "provider_entity_id": str(native),
        }
        connection.execute(
            """INSERT INTO football.product_identity_admissions
                 (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,
                  disposition,reason,source_snapshot_id,source_observed_at,evidence,evidence_sha256)
               VALUES (%s,%s,%s,%s,%s,'CROSSWALK','fixture test',%s,%s,%s::jsonb,%s)""",
            (
                kind,
                mapping,
                canonical,
                provider_code,
                str(native),
                snapshot,
                acquired,
                json.dumps(proof),
                sha256_json(proof),
            ),
        )


def test_first_verified_score_publishes_to_a_live_fixture_without_a_score(
    connection: Connection[Any], tmp_path: Path
) -> None:
    # P03 live-score audit: LIVE with null scores, then a provider score that has
    # neither a football minute nor a provider update time used to be UNORDERED.
    sync, fixture_id, _, snapshot_id, live, kickoff, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    connection.execute(
        "UPDATE football.product_fixtures SET status='LIVE',home_score=NULL,away_score=NULL,"
        "updated_at=%s WHERE fixture_id=%s",
        (kickoff + timedelta(minutes=5), fixture_id),
    )
    unclocked = replace(
        live,
        home_score=0,
        away_score=0,
        minute=None,
        source_updated_at=None,
        observed_at=kickoff + timedelta(minutes=30),
    )
    sync._store_observation(unclocked, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(unclocked, fixture_id, snapshot_id) == 1
    score = "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s"
    assert connection.execute(score, (fixture_id,)).fetchone() == ("LIVE", 0, 0)
    # Once a score is held, an unclocked different score is not a newer fact.
    other = replace(unclocked, home_score=1, observed_at=kickoff + timedelta(minutes=31))
    sync._store_observation(other, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(other, fixture_id, snapshot_id) == 0
    assert connection.execute(score, (fixture_id,)).fetchone() == ("LIVE", 0, 0)


def test_explicit_half_time_replaces_a_first_half_stoppage_clock_and_second_half_resumes(
    connection: Connection[Any], tmp_path: Path
) -> None:
    # 16 November operating replay: 51 HT observations after 44'-47' were UNORDERED,
    # so fixtures stayed at 45'/46' through half time.
    sync, fixture_id, _, snapshot_id, live, kickoff, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    state = "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s"

    def publish(row: Any) -> int:
        sync._store_observation(row, snapshot_id, fixture_id)
        return sync._update_canonical_fixture(row, fixture_id, snapshot_id)

    stoppage = replace(
        live,
        status="LIVE",
        home_score=0,
        away_score=1,
        minute=46,
        added_time=None,
        source_updated_at=None,
        observed_at=kickoff + timedelta(minutes=47),
    )
    assert publish(stoppage) == 1
    half_time = replace(
        stoppage, status="HALF_TIME", minute=None, observed_at=kickoff + timedelta(minutes=50)
    )
    assert publish(half_time) == 1
    assert connection.execute(state, (fixture_id,)).fetchone() == ("HALF_TIME", 0, 1)
    # A body identical to the first-half stoppage one keeps its first observation
    # time, so it cannot prove play resumed; HT holds until a distinct clock arrives.
    assert publish(replace(stoppage, observed_at=kickoff + timedelta(minutes=63))) == 0
    second_half = replace(stoppage, minute=47, observed_at=kickoff + timedelta(minutes=64))
    assert publish(second_half) == 1
    assert connection.execute(state, (fixture_id,)).fetchone() == ("LIVE", 0, 1)
    # A cached HT body keeps its first observation time and cannot revert play.
    replay = replace(half_time, observed_at=kickoff + timedelta(minutes=66))
    assert publish(replay) == 0
    assert connection.execute(state, (fixture_id,)).fetchone() == ("LIVE", 0, 1)


DOBRUDZHA, ETAR = (2701, 10140, "Dobrudzha Dobrich"), (2702, 10135, "Etar")


def seed_stale_provisional_link(
    connection: Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, UUID, UUID, UUID, UUID, datetime, datetime]:
    """FotMob saw the match before its teams were admitted, then moved the kickoff.

    Mirrors Dobrudzha vs Etar (FotMob 5874272): a provider-scoped PROVISIONAL copy
    keeps the native binding at the old kickoff while API-Football owns the VERIFIED
    fixture at the revised kickoff, in the same competition and season.
    """
    kickoff = datetime(2026, 11, 14, 16, tzinfo=UTC)
    revised = datetime(2026, 11, 15, 11, 30, tzinfo=UTC)
    acquired = kickoff - timedelta(days=31)
    api = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
    api_row = {
        "league": {
            "id": 173,
            "name": "Second League",
            "country": "Bulgaria",
            "season": 2026,
            "round": "Regular Season - 14",
        },
        "teams": {
            "home": {"id": DOBRUDZHA[0], "name": DOBRUDZHA[2]},
            "away": {"id": ETAR[0], "name": ETAR[2]},
        },
        "fixture": {
            "id": 1571620,
            "date": revised.isoformat(),
            "status": {"short": "NS"},
            "venue": {},
        },
        "goals": {"home": None, "away": None},
    }
    api_at = acquired + timedelta(days=25)
    api_snapshot = api._record_response(
        "fixtures-2026-11-15",
        ApiResponse(
            "/fixtures", api_at, json.dumps({"response": [api_row]}).encode(), (api_row,), None
        ),
    )
    api._store_competitions(
        [
            {
                "league": api_row["league"],
                "country": {"name": "Bulgaria"},
                "seasons": [{"year": 2026, "current": True}],
            }
        ],
        api_snapshot,
        acquired,
    )
    competition = stable_id("competition", "api_football", "173")
    home, away = (
        api._team_id({"id": team[0], "name": team[2]}, "Bulgaria", api_snapshot, acquired)
        for team in (DOBRUDZHA, ETAR)
    )
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    old_payload = {
        "details": {"id": 9096, "name": "Second League", "selectedSeason": "2026/2027"},
        "fixtures": {
            "allMatches": [
                {
                    "id": 5874272,
                    "round": "14",
                    "home": {"id": DOBRUDZHA[1], "name": DOBRUDZHA[2]},
                    "away": {"id": ETAR[1], "name": ETAR[2]},
                    "status": {
                        "utcTime": kickoff.isoformat(),
                        "started": False,
                        "finished": False,
                        "cancelled": False,
                    },
                }
            ]
        },
    }
    old_raw = json.dumps(old_payload).encode()
    old_response = FotmobResponse(
        "/leagues", acquired, hashlib.sha256(old_raw).hexdigest(), old_raw, old_payload
    )
    old_snapshot = fotmob._record_response("league-9096-2026/2027", old_response)
    (old,) = _fotmob_season_rows(old_response, "9096", "2026/2027")
    _seed_schedule_crosswalks(connection, old_snapshot, 9096, competition)
    provisional = fotmob._create_provider_scoped_fixture(
        old, old_snapshot, season_label="2026/2027"
    )
    assert provisional == stable_id("provider-scoped-match", "fotmob", "5874272")
    fotmob._store_observation(old, old_snapshot, provisional)
    assert connection.execute(
        """SELECT identity_status,home_team_id<>%s
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (home, provisional),
    ).fetchone() == ("PROVISIONAL", True)
    _admit_fotmob_teams(connection, old_snapshot, (DOBRUDZHA[1], home), (ETAR[1], away))
    api._store_fixtures([api_row], api_snapshot, api_at)
    admit_provider_mappings(connection, tmp_path, "api_football")
    survivor = fixture_identity(competition, "2026", revised, home, away)
    assert api._mapped_match_id("api_football", "1571620") == survivor
    return fotmob, provisional, survivor, competition, home, away, revised, api_at


def _admit_fotmob_teams(
    connection: Connection[Any], snapshot: UUID, *teams: tuple[int, UUID]
) -> None:
    """Close the provider-scoped team mappings and admit the verified teams."""
    switch = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    provider, resource, digest = connection.execute(
        """SELECT s.provider_id,r.id,r.sha256 FROM football.source_snapshots s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id WHERE s.id=%s""",
        (snapshot,),
    ).fetchone()
    for native, canonical in teams:
        connection.execute(
            """UPDATE football.team_provider_mappings SET valid_to=%s
               WHERE provider_id=%s AND provider_team_id=%s AND valid_to IS NULL""",
            (switch, provider, str(native)),
        )
        mapping = connection.execute(
            """INSERT INTO football.team_provider_mappings
                   (team_id,provider_id,provider_team_id,valid_from,first_seen_at,last_seen_at,
                    mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,%s,'explicit_crosswalk',1,%s) RETURNING id""",
            (canonical, provider, str(native), switch, switch, switch, snapshot),
        ).fetchone()[0]
        proof = {
            "source_resource_id": str(resource),
            "sha256": digest,
            "provider_entity_id": str(native),
        }
        connection.execute(
            """INSERT INTO football.product_identity_admissions
                 (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,
                  disposition,reason,source_snapshot_id,source_observed_at,evidence,evidence_sha256)
               VALUES ('team',%s,%s,'fotmob',%s,'CROSSWALK','fixture test',%s,%s,%s::jsonb,%s)""",
            (
                mapping,
                canonical,
                str(native),
                snapshot,
                switch,
                json.dumps(proof),
                sha256_json(proof),
            ),
        )


def fotmob_final(
    fotmob: OperationalProviderSync, kickoff: datetime, observed: datetime, score: tuple[int, int]
) -> tuple[Any, UUID]:
    match = {
        "id": 5874272,
        "tournamentStage": "14",
        "home": {"id": DOBRUDZHA[1], "name": DOBRUDZHA[2], "score": score[0]},
        "away": {"id": ETAR[1], "name": ETAR[2], "score": score[1]},
        "status": {
            "utcTime": kickoff.isoformat(),
            "started": True,
            "finished": True,
            "cancelled": False,
            "scoreStr": f"{score[0]} - {score[1]}",
            "reason": {"short": "FT"},
        },
    }
    payload = {"leagues": [{"id": 9096, "name": "Second League", "matches": [match]}]}
    raw = json.dumps(payload).encode()
    response = FotmobResponse("/matches", observed, hashlib.sha256(raw).hexdigest(), raw, payload)
    snapshot = fotmob._record_response("fixtures-2026-11-15", response)
    (row,) = normalize_daily_matches(response)
    assert (row.status, row.result_score_basis) == ("FINISHED", "REGULATION_90")
    return row, snapshot


def test_revised_kickoff_retires_stale_provisional_native_binding(
    connection: Connection[Any], tmp_path: Path
) -> None:
    fotmob, provisional, survivor, competition, home, away, revised, api_at = (
        seed_stale_provisional_link(connection, tmp_path)
    )
    final, snapshot = fotmob_final(fotmob, revised, revised + timedelta(hours=2), (2, 2))

    assert fotmob._ingest_observations([final], snapshot, SyncCounts()) == [(final, survivor)]

    assert connection.execute(
        """SELECT representative_fixture_id,resolution_status,
                  evidence_json->'schedule_move'->>'previous_kickoff_at'
           FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (provisional,),
    ).fetchone() == (survivor, "DUPLICATE_RESOLVED", "2026-11-14T16:00:00+00:00")
    assert connection.execute(
        "SELECT home_goals,away_goals FROM football.product_team_match_history WHERE fixture_id=%s",
        (survivor,),
    ).fetchone() == (2, 2)
    assert _serving_schedule(connection, competition, home, away) == [(survivor, revised)]
    # The original provisional fixture and its native mapping history are kept.
    assert connection.execute(
        "SELECT kickoff_at FROM football.product_fixtures WHERE fixture_id=%s", (provisional,)
    ).fetchone() == (datetime(2026, 11, 14, 16, tzinfo=UTC),)
    # Replaying the same evidence is idempotent.
    resolutions = (
        "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s"
    )
    before = connection.execute(resolutions, (provisional,)).fetchone()
    assert fotmob._ingest_observations([final], snapshot, SyncCounts()) == [(final, survivor)]
    assert connection.execute(resolutions, (provisional,)).fetchone() == before


@pytest.mark.parametrize("blocker", ["other_season", "other_provider_observed", "distinct_fixture"])
def test_revised_kickoff_keeps_unproven_provisional_binding_for_review(
    connection: Connection[Any], tmp_path: Path, blocker: str
) -> None:
    fotmob, provisional, survivor, competition, home, away, revised, api_at = (
        seed_stale_provisional_link(connection, tmp_path)
    )
    if blocker == "other_season":
        other = stable_id("season", competition, "2025")
        connection.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s) "
            "ON CONFLICT DO NOTHING",
            (other, competition),
        )
        connection.execute(
            "UPDATE football.matches SET season_id=%s WHERE id=%s", (other, provisional)
        )
    elif blocker == "other_provider_observed":
        connection.execute(
            """INSERT INTO football.product_provider_fixture_observations
                 (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
                  canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,
                  observed_at,stale_after,last_fetched_at,provider_home_team_id,
                  provider_away_team_id)
               SELECT md5(random()::text)||md5(random()::text),'pitchapi','m_Other',
                      'l_Other',fixture_id,
                      (SELECT source_snapshot_id FROM football.product_provider_fixture_observations
                        WHERE canonical_fixture_id=%s LIMIT 1),
                      kickoff_at,'SCHEDULED',%s,%s,%s,'t_Home','t_Away'
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (provisional, api_at, api_at, api_at, provisional),
        )
    else:
        # A separate verified meeting of the same teams near the old kickoff.
        distinct = fixture_identity(
            competition, "2026", datetime(2026, 11, 12, 16, tzinfo=UTC), home, away
        )
        connection.execute(
            "INSERT INTO football.matches(id,competition_id,season_id) VALUES (%s,%s,%s)",
            (distinct, competition, stable_id("season", competition, 2026)),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures
                   (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                    forecast_availability,updated_at,identity_status)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s,'VERIFIED')""",
            (distinct, competition, home, away, datetime(2026, 11, 12, 16, tzinfo=UTC), api_at),
        )
    final, snapshot = fotmob_final(fotmob, revised, revised + timedelta(hours=2), (2, 2))

    assert fotmob._ingest_observations([final], snapshot, SyncCounts()) == [(final, None)]

    assert connection.execute(
        "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s",
        (provisional,),
    ).fetchone() == (0,)
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
        (survivor,),
    ).fetchone() == (0,)
    assert connection.execute(
        """SELECT disposition,reason FROM football.product_provider_mapping_decisions
           WHERE provider_code='fotmob' AND provider_match_id='5874272' AND source_snapshot_id=%s
             AND disposition='CONTRADICTORY'""",
        (snapshot,),
    ).fetchone() == (
        "CONTRADICTORY",
        "existing match mapping conflicts with exact fixture candidate",
    )


SCOPED_KICKOFF = datetime(2026, 11, 15, 14, tzinfo=UTC)


def api_football_verified_fixture(
    connection: Connection[Any],
    tmp_path: Path,
    league: tuple[int, str, str],
    teams: tuple[tuple[int, str], tuple[int, str]],
    fixture_number: int,
    kickoff: datetime = SCOPED_KICKOFF,
    *,
    round_name: str | None = None,
) -> tuple[UUID, UUID, UUID, UUID]:
    """An API-Football VERIFIED fixture: (competition, home, away, fixture)."""
    acquired = kickoff - timedelta(days=10)
    api = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
    row = {
        "league": {"id": league[0], "name": league[1], "country": league[2], "season": 2026},
        "teams": {
            "home": {"id": teams[0][0], "name": teams[0][1]},
            "away": {"id": teams[1][0], "name": teams[1][1]},
        },
        "fixture": {
            "id": fixture_number,
            "date": kickoff.isoformat(),
            "status": {"short": "NS"},
            "venue": {},
        },
        "goals": {"home": None, "away": None},
    }
    if round_name is not None:
        row["league"]["round"] = round_name
    snapshot = api._record_response(
        f"fixtures-{fixture_number}",
        ApiResponse("/fixtures", acquired, json.dumps({"response": [row]}).encode(), (row,), None),
    )
    api._store_competitions(
        [
            {
                "league": row["league"],
                "country": {"name": league[2]},
                "seasons": [
                    {"year": 2026, "current": True, "start": "2026-08-01", "end": "2027-05-31"}
                ],
            }
        ],
        snapshot,
        acquired,
    )
    competition = stable_id("competition", "api_football", str(league[0]))
    home, away = (
        api._team_id({"id": team[0], "name": team[1]}, league[2], snapshot, acquired)
        for team in teams
    )
    api._store_fixtures([row], snapshot, acquired)
    admit_provider_mappings(connection, tmp_path, "api_football")
    fixture = api._mapped_match_id("api_football", str(fixture_number))
    assert fixture is not None
    return competition, home, away, fixture


def fotmob_daily(
    fotmob: OperationalProviderSync,
    leagues: list[tuple[str, list[tuple[int, tuple[int, str], tuple[int, str]]]]],
    observed: datetime,
    kickoff: datetime = SCOPED_KICKOFF,
    score: tuple[int, int] | None = None,
) -> tuple[list[Any], UUID]:
    """One FotMob daily payload; every league row carries primaryId 147."""

    def match(number: int, home: tuple[int, str], away: tuple[int, str]) -> dict[str, Any]:
        status: dict[str, Any] = {
            "utcTime": kickoff.isoformat(),
            "started": score is not None,
            "finished": score is not None,
            "cancelled": False,
        }
        if score is not None:
            status |= {"scoreStr": f"{score[0]} - {score[1]}", "reason": {"short": "FT"}}
        return {
            "id": number,
            "tournamentStage": "12",
            "home": {"id": home[0], "name": home[1]},
            "away": {"id": away[0], "name": away[1]},
            "status": status,
        }

    payload = {
        "leagues": [
            {
                "id": 942844 + index,
                "primaryId": 147,
                "name": name,
                "ccode": "ITA",
                "matches": [match(*item) for item in matches],
            }
            for index, (name, matches) in enumerate(leagues)
        ]
    }
    raw = json.dumps(payload).encode()
    response = FotmobResponse("/matches", observed, hashlib.sha256(raw).hexdigest(), raw, payload)
    snapshot = fotmob._record_response(f"fixtures-{observed:%Y-%m-%d-%H%M%S}", response)
    return list(normalize_daily_matches(response)), snapshot


def admit_fotmob_competition(
    connection: Connection[Any], snapshot: UUID, native: str, canonical: UUID, scope: str = ""
) -> UUID:
    provider, resource, digest, acquired = connection.execute(
        """SELECT s.provider_id,r.id,r.sha256,s.acquired_at FROM football.source_snapshots s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id WHERE s.id=%s""",
        (snapshot,),
    ).fetchone()
    mapping = connection.execute(
        """INSERT INTO football.competition_provider_mappings
               (competition_id,provider_id,provider_competition_id,provider_competition_scope,
                first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,%s,'explicit_crosswalk',1,%s) RETURNING id""",
        (canonical, provider, native, scope, acquired, acquired, snapshot),
    ).fetchone()[0]
    proof = {"source_resource_id": str(resource), "sha256": digest, "provider_entity_id": native}
    connection.execute(
        """INSERT INTO football.product_identity_admissions
             (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,
              disposition,reason,source_snapshot_id,source_observed_at,evidence,evidence_sha256)
           VALUES ('competition',%s,%s,'fotmob',%s,'CROSSWALK','fixture test',
                   %s,%s,%s::jsonb,%s)""",
        (mapping, canonical, native, snapshot, acquired, json.dumps(proof), sha256_json(proof)),
    )
    return mapping


GROUP_A = ((5001, 70101, "Ascoli"), (5002, 70102, "Arezzo"))
GROUP_B = ((5003, 70103, "Vicenza"), (5004, 70104, "Padova"))


def _seed_serie_c_groups(
    connection: Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, UUID, UUID]:
    group_a = api_football_verified_fixture(
        connection,
        tmp_path,
        (138, "Serie C - Girone A", "Italy"),
        ((GROUP_A[0][0], GROUP_A[0][2]), (GROUP_A[1][0], GROUP_A[1][2])),
        8001,
    )
    group_b = api_football_verified_fixture(
        connection,
        tmp_path,
        (942, "Serie C - Girone B", "Italy"),
        ((GROUP_B[0][0], GROUP_B[0][2]), (GROUP_B[1][0], GROUP_B[1][2])),
        8002,
    )
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    _, snapshot = fotmob_daily(
        fotmob,
        [
            ("Serie C Grp. A", [(6001, GROUP_A[0][1:], GROUP_A[1][1:])]),
            ("Serie C Grp. B", [(6002, GROUP_B[0][1:], GROUP_B[1][1:])]),
        ],
        SCOPED_KICKOFF - timedelta(days=2),
    )
    admit_fotmob_competition(connection, snapshot, "147", group_a[0], "serie c grp a")
    admit_fotmob_competition(connection, snapshot, "147", group_b[0], "serie c grp b")
    _admit_fotmob_teams(
        connection,
        snapshot,
        (GROUP_A[0][1], group_a[1]),
        (GROUP_A[1][1], group_a[2]),
        (GROUP_B[0][1], group_b[1]),
        (GROUP_B[1][1], group_b[2]),
    )
    return fotmob, group_a[3], group_b[3], snapshot


def test_one_native_competition_id_resolves_each_group_to_its_own_competition(
    connection: Connection[Any], tmp_path: Path
) -> None:
    fotmob, fixture_a, fixture_b, _ = _seed_serie_c_groups(connection, tmp_path)
    rows, snapshot = fotmob_daily(
        fotmob,
        [
            ("Serie C Grp. A", [(6001, GROUP_A[0][1:], GROUP_A[1][1:])]),
            ("Serie C Grp. B", [(6002, GROUP_B[0][1:], GROUP_B[1][1:])]),
        ],
        SCOPED_KICKOFF - timedelta(hours=1),
    )

    resolved = dict(
        (row.provider_match_id, fixture)
        for row, fixture in fotmob._ingest_observations(rows, snapshot, SyncCounts())
    )

    assert resolved == {"6001": fixture_a, "6002": fixture_b}
    # A group without a scoped mapping is never folded into a mapped group.
    (other,), other_snapshot = fotmob_daily(
        fotmob,
        [("Serie C Grp. C", [(6003, (70105, "Pescara"), (70106, "Bari"))])],
        SCOPED_KICKOFF - timedelta(minutes=30),
    )
    assert fotmob._resolve_fixture(other, other_snapshot) is None
    provisional = fotmob._create_provider_scoped_fixture(
        other, other_snapshot, season_label="2026/2027"
    )
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s",
        (provisional,),
    ).fetchone()
    assert competition == (
        stable_id("provider-scoped-competition", "fotmob", "147", "serie c grp c"),
    )


def test_a_native_competition_id_is_never_scoped_and_unscoped_at_once(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _, fixture_a, _, snapshot = _seed_serie_c_groups(connection, tmp_path)
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (fixture_a,)
    ).fetchone()[0]
    with (
        pytest.raises(psycopg.errors.RaiseException, match="scoped and unscoped"),
        connection.transaction(),
    ):
        admit_fotmob_competition(connection, snapshot, "147", competition)
    with pytest.raises(psycopg.errors.ExclusionViolation), connection.transaction():
        admit_fotmob_competition(connection, snapshot, "147", competition, "serie c grp a")
    assert connection.execute(
        """SELECT provider_competition_scope FROM football.provider_mapping_history
           WHERE subject_type='competition' AND provider_entity_id='147'
           ORDER BY provider_competition_scope"""
    ).fetchall() == [("serie c grp a",), ("serie c grp b",)]


def _double_round_robin(
    teams: tuple[tuple[int, int, str], ...],
) -> list[tuple[tuple[int, int, str], tuple[int, int, str]]]:
    return [(home, away) for home in teams for away in teams if home != away]


def test_competition_first_discovery_admits_each_group_and_links_new_matches(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product import identity_evidence
    from football.product.competition_discovery import (
        apply_plan,
        discover,
        reevaluate_affected,
    )

    # Each group needs evidence from several kickoff batches to clear the same threshold.
    monkeypatch.setattr(identity_evidence, "_FIXTURE_KICKOFF_BATCH_SIZE", 2)
    groups = {
        "Serie C Grp. A": ((138, "Serie C - Girone A"), GROUP_A + ((5005, 70107, "Pineto"),)),
        "Serie C Grp. B": ((942, "Serie C - Girone B"), GROUP_B + ((5006, 70108, "Trento"),)),
    }
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    expected: dict[str, UUID] = {}
    number = 9000
    for name, (league, teams) in groups.items():
        for round_index, (home, away) in enumerate(_double_round_robin(teams)):
            number += 1
            kickoff = SCOPED_KICKOFF - timedelta(days=7 * (round_index + 1))
            _, _, _, fixture = api_football_verified_fixture(
                connection,
                tmp_path,
                (league[0], league[1], "Italy"),
                ((home[0], home[2]), (away[0], away[2])),
                number,
                kickoff,
            )
            rows, snapshot = fotmob_daily(
                fotmob,
                [(name, [(number, home[1:], away[1:])])],
                kickoff + timedelta(hours=3),
                kickoff,
                (1, 0),
            )
            fotmob._ingest_observations(rows, snapshot, SyncCounts(), create_missing=False)
            expected[str(number)] = fixture
    plan = discover(connection, "fotmob")
    competitions = {r["write_scope"]: r for r in plan["competitions"]}
    assert {scope: r["decision"] for scope, r in competitions.items()} == {
        "serie c grp a": "ADMIT",
        "serie c grp b": "ADMIT",
    }
    assert {r["decision"] for r in plan["teams"]} == {"ADMIT"}
    assert len(plan["teams"]) == 6

    counts = apply_plan(connection, tmp_path, plan, "TEST_OWNER_DECISION")

    assert counts == {"competitions": 2, "teams": 6}
    assert apply_plan(connection, tmp_path, discover(connection, "fotmob"), "TEST") == {}
    # Re-evaluating the affected natives links each retained final to its own group.
    assert reevaluate_affected(connection, tmp_path, plan) == {"linked": 12}
    resolved = dict(
        connection.execute(
            """SELECT DISTINCT ON (provider_match_id) provider_match_id,canonical_fixture_id
               FROM football.product_provider_fixture_observations
               WHERE provider_code='fotmob' ORDER BY provider_match_id,observed_at DESC,
                        canonical_fixture_id IS NULL"""
        ).fetchall()
    )
    assert reevaluate_affected(connection, tmp_path, plan) == {}
    assert resolved == expected

    # A third label on the same native league remains inventory only.
    (other,), other_snapshot = fotmob_daily(
        fotmob,
        [("Serie C Grp. B Women", [(9999, GROUP_A[0][1:], GROUP_A[1][1:])])],
        SCOPED_KICKOFF + timedelta(hours=3),
        SCOPED_KICKOFF,
        (1, 0),
    )
    assert fotmob._store_observation(other, other_snapshot, None)
    enqueue_seasons(fotmob, "147", ["2025/2026"])
    coverage = history_coverage(connection)
    assert {
        row["competition"]: row["provider_fixtures"]
        for row in coverage["provider_history_depth"]
        if row["provider"] == "fotmob" and row["provider_competition_id"] == "147"
    } == {"Serie C - Girone A": 6, "Serie C - Girone B": 6}
    native = [
        (row["provider_fixtures"], row["advertised_scopes"])
        for row in coverage["provider_history_native_inventory"]
        if row["provider"] == "fotmob" and row["provider_competition_id"] == "147"
    ]
    assert native == [(13, 1)]
    assert all(
        row["advertised_scopes"] == 0
        for row in coverage["provider_history_depth"]
        if row["provider"] == "fotmob" and row["provider_competition_id"] == "147"
    )


def _finished_with_history(
    connection: Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, UUID, PitchApiFixture]:
    """A PitchAPI 2-1 final that has qualified as this fixture's history row."""
    sync, fixture_id, _provisional, snapshot_id, live, kickoff, _acquired = (
        seed_reviewed_operational_fixture(connection, tmp_path)
    )
    finished = replace(
        live,
        status="FINISHED",
        provider_status="Finished",
        home_score=2,
        away_score=1,
        minute=None,
        period="FULL_TIME",
        source_updated_at=kickoff + timedelta(hours=2),
        observed_at=kickoff + timedelta(hours=2, minutes=1),
        result_score_basis="REGULATION_90",
    )
    assert sync._store_observation(finished, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(finished, fixture_id, snapshot_id) == 1
    connection.execute(
        """UPDATE football.product_team_match_history
              SET home_goals = 2, away_goals = 1, source_provider_code = 'pitchapi',
                  source_snapshot_id = %s
            WHERE fixture_id = %s""",
        (snapshot_id, fixture_id),
    )
    return sync, fixture_id, snapshot_id, finished


def _result_state(connection: Connection[Any], fixture_id: UUID) -> tuple[Any, ...]:
    return connection.execute(
        """SELECT fixture.home_score, fixture.away_score, history.home_goals,
                  history.away_goals, history.source_provider_code, history.source_snapshot_id,
                  (SELECT count(*) FROM football.product_match_history_decisions decision
                    WHERE decision.fixture_id = fixture.fixture_id),
                  (SELECT count(*) FROM football.product_source_result_conflicts conflict
                    WHERE conflict.canonical_match_id = fixture.fixture_id)
             FROM football.product_fixtures fixture
             JOIN football.product_team_match_history history USING (fixture_id)
            WHERE fixture.fixture_id = %s""",
        (fixture_id,),
    ).fetchone()


def _quarantine_state(connection: Connection[Any], fixture_id: UUID) -> tuple[bool, bool]:
    """Whether a quarantine is open, and whether history is forecast-eligible now."""
    row = connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.product_result_quarantines
                           WHERE fixture_id = %s AND released_at IS NULL),
                  EXISTS (SELECT 1 FROM football.product_eligible_history_at(clock_timestamp())
                           WHERE fixture_id = %s)""",
        (fixture_id, fixture_id),
    ).fetchone()
    assert row is not None
    return bool(row[0]), bool(row[1])


def test_same_provider_correction_waits_while_another_provider_disagrees(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    decisions = _result_state(connection, fixture_id)[6]
    # An independent provider reports the same 2-1 final.
    fotmob = OperationalProviderSync(
        connection, tmp_path, provider_code="fotmob", minimum_interval_seconds=0
    )
    assert fotmob._store_observation(
        replace(finished, provider_match_id="9000001"), snapshot_id, fixture_id
    )
    corrected = replace(
        finished,
        away_score=2,
        source_updated_at=finished.observed_at + timedelta(minutes=30),
        observed_at=finished.observed_at + timedelta(minutes=31),
    )
    corrected_snapshot = sync._record_response(
        "fixtures-2026-10-09-corrected",
        PitchApiResponse(
            path="/v1/date/2026-10-09",
            fetched_at=corrected.observed_at,
            sha256="c" * 64,
            raw=b"{}",
            data={},
        ),
    )
    assert sync._store_observation(corrected, corrected_snapshot, fixture_id)

    # A cross-provider disagreement: the fixture and history keep the first final,
    # and repeated snapshots of the same correction record one review conflict.
    for snapshot in (corrected_snapshot, snapshot_id, corrected_snapshot):
        assert sync._update_canonical_fixture(corrected, fixture_id, snapshot) == 0
    # The disputed final leaves forecast-eligible history through one appended decision.
    assert _result_state(connection, fixture_id) == (
        2,
        1,
        2,
        1,
        "pitchapi",
        snapshot_id,
        decisions + 1,
        1,
    )
    assert _quarantine_state(connection, fixture_id) == (True, False)

    # Once it independently publishes the corrected final, fixture and history follow,
    # with provenance kept on the correcting provider's own snapshot.
    assert fotmob._store_observation(
        replace(
            corrected,
            provider_match_id="9000001",
            observed_at=corrected.observed_at + timedelta(minutes=1),
        ),
        snapshot_id,
        fixture_id,
    )
    assert sync._update_canonical_fixture(corrected, fixture_id, corrected_snapshot) == 1
    assert _result_state(connection, fixture_id) == (
        2,
        2,
        2,
        2,
        "pitchapi",
        corrected_snapshot,
        decisions + 3,
        1,
    )
    # Every provider now agrees: the quarantine is released, not deleted.
    assert _quarantine_state(connection, fixture_id) == (False, True)
    assert connection.execute(
        """SELECT count(*), count(released_at) FROM football.product_result_quarantines
            WHERE fixture_id = %s""",
        (fixture_id,),
    ).fetchone() == (1, 1)
    # Replays are idempotent.
    assert sync._update_canonical_fixture(corrected, fixture_id, corrected_snapshot) == 0
    assert _result_state(connection, fixture_id)[6:] == (decisions + 3, 1)
    # Earlier cutoffs still see the score known at the time.
    assert [
        row[0]
        for row in connection.execute(
            """SELECT away_goals FROM football.product_match_history_decisions
                WHERE fixture_id = %s ORDER BY decided_at DESC, decision_id DESC LIMIT 2""",
            (fixture_id,),
        ).fetchall()
    ] == [2, 1]


def test_history_follows_a_fixture_corrected_by_another_provider(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    decisions = _result_state(connection, fixture_id)[6]
    # Another provider's fixture upsert (API-Football's path) corrected the score.
    connection.execute(
        "UPDATE football.product_fixtures SET away_score = 2 WHERE fixture_id = %s",
        (fixture_id,),
    )
    # History's provider has not published that score itself: nothing changes.
    assert correct_stale_history(connection, fixture_id) == 0
    assert _result_state(connection, fixture_id)[:4] == (2, 2, 2, 1)
    # History's provider still reports 2-1 against a 2-2 fixture: disputed.
    assert _quarantine_state(connection, fixture_id) == (True, False)

    corrected = replace(
        finished, away_score=2, observed_at=finished.observed_at + timedelta(minutes=31)
    )
    assert sync._store_observation(corrected, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(corrected, fixture_id, snapshot_id) == 1
    assert _result_state(connection, fixture_id) == (
        2,
        2,
        2,
        2,
        "pitchapi",
        snapshot_id,
        decisions + 3,
        0,
    )
    assert _quarantine_state(connection, fixture_id) == (False, True)
    assert correct_stale_history(connection, fixture_id) == 0


def test_single_provider_premature_final_is_superseded_by_its_later_final(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """FotMob-only pattern seen on 21 October: FT 0-3, then 0-4, then 3-5 (LC-11)."""
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    before = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    assert _quarantine_state(connection, fixture_id) == (False, True)
    # Each later final from the same provider match replaces the one before it,
    # and team history follows on the provider's own row.
    for minutes, home, away in ((5, 2, 3), (44, 3, 5)):
        later = replace(
            finished,
            home_score=home,
            away_score=away,
            source_updated_at=None,
            observed_at=finished.observed_at + timedelta(minutes=minutes),
        )
        assert sync._store_observation(later, snapshot_id, fixture_id)
        assert sync._update_canonical_fixture(later, fixture_id, snapshot_id) == 1
        assert _result_state(connection, fixture_id)[:5] == (home, away, home, away, "pitchapi")
    # The quarantine each new final opened is released, not deleted.
    assert _quarantine_state(connection, fixture_id) == (False, True)
    assert connection.execute(
        """SELECT count(*), count(released_at) FROM football.product_result_quarantines
            WHERE fixture_id = %s""",
        (fixture_id,),
    ).fetchone() == (2, 2)
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_mapping_decisions
            WHERE candidate_fixture_id = %s AND reason = 'SAME_PROVIDER_FINAL_SUPERSEDED'""",
        (fixture_id,),
    ).fetchone() == (2,)
    # Re-ingesting the latest final and replaying an earlier one change nothing:
    # the provider stopped reporting 2-1 before it reported 3-5.
    assert sync._update_canonical_fixture(later, fixture_id, snapshot_id) == 0
    assert sync._store_observation(finished, snapshot_id, fixture_id) is False
    assert sync._update_canonical_fixture(finished, fixture_id, snapshot_id) == 0
    assert _result_state(connection, fixture_id)[:2] == (3, 5)
    with connection.transaction():
        assert supersede_provider_finals(connection, "pitchapi") == 0
    # An earlier knowledge cutoff still sees the value it saw.
    assert connection.execute(
        """SELECT home_goals, away_goals FROM football.product_eligible_history_at(%s)
            WHERE fixture_id = %s""",
        (before, fixture_id),
    ).fetchone() == (2, 1)
    # Reconciliation finds nothing left to do, so a rerun writes nothing.
    assert preview(connection)["to_quarantine"] == 0
    assert reconcile(connection) == {"QUARANTINED": 0, "RELEASED": 0, "UNCHANGED": 0}
    # Quarantines are append-only.
    with pytest.raises(ObjectNotInPrerequisiteState), connection.transaction():
        connection.execute(
            "DELETE FROM football.product_result_quarantines WHERE fixture_id = %s", (fixture_id,)
        )


def _stored_superseding_final(
    connection: Connection[Any], tmp_path: Path
) -> tuple[UUID, PitchApiFixture]:
    """A later same-provider final stored without the writer, as legacy rows were."""
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    revised = replace(
        finished,
        away_score=3,
        source_updated_at=None,
        observed_at=finished.observed_at + timedelta(minutes=45),
    )
    assert sync._store_observation(revised, snapshot_id, fixture_id)
    assert _quarantine_state(connection, fixture_id) == (True, False)
    return fixture_id, revised


def test_scheduled_pass_repairs_a_final_its_provider_superseded(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """LC-11 repair: finals superseded before the rule existed are replaced on sync."""
    fixture_id, _revised = _stored_superseding_final(connection, tmp_path)
    with connection.transaction():
        assert supersede_provider_finals(connection, "pitchapi") == 1
        assert supersede_provider_finals(connection, "pitchapi") == 0
    assert _result_state(connection, fixture_id)[:5] == (2, 3, 2, 3, "pitchapi")
    assert _quarantine_state(connection, fixture_id) == (False, True)


def test_scoreless_final_cannot_replace_existing_score(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    original = _result_state(connection, fixture_id)[:6]
    scoreless = replace(
        finished,
        home_score=None,
        away_score=None,
        source_updated_at=None,
        observed_at=finished.observed_at + timedelta(minutes=10),
    )
    assert sync._store_observation(scoreless, snapshot_id, fixture_id)
    assert sync._update_canonical_fixture(scoreless, fixture_id, snapshot_id) == 0
    assert supersede_provider_finals(connection, "pitchapi", [fixture_id]) == 0
    assert _result_state(connection, fixture_id)[:6] == original
    assert _quarantine_state(connection, fixture_id) == (False, True)

    corrected = replace(
        finished,
        away_score=3,
        source_updated_at=None,
        observed_at=finished.observed_at + timedelta(minutes=20),
    )
    assert sync._store_observation(corrected, snapshot_id, fixture_id)
    refreshed = replace(scoreless, observed_at=finished.observed_at + timedelta(minutes=30))
    assert not sync._store_observation(refreshed, snapshot_id, fixture_id)
    assert supersede_provider_finals(connection, "pitchapi", [fixture_id]) == 1
    assert supersede_provider_finals(connection, "pitchapi", [fixture_id]) == 0
    assert _result_state(connection, fixture_id)[:4] == (2, 3, 2, 3)
    assert _quarantine_state(connection, fixture_id) == (False, True)


def test_registered_review_evidence_holds_a_same_provider_supersession(
    connection: Connection[Any], tmp_path: Path
) -> None:
    fixture_id, _revised = _stored_superseding_final(connection, tmp_path)
    connection.execute(
        "SELECT football.register_result_review_evidence(%s, %s::jsonb, 'owner:test')",
        (fixture_id, json.dumps({"claims": [], "note": "owner review"})),
    )
    with connection.transaction():
        assert supersede_provider_finals(connection, "pitchapi") == 0
    assert _result_state(connection, fixture_id)[:4] == (2, 1, 2, 1)
    assert _quarantine_state(connection, fixture_id) == (True, False)


def test_reconcile_opens_quarantines_for_disputes_recorded_before_detection(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    connection.execute(
        "ALTER TABLE football.product_provider_fixture_observations "
        "DISABLE TRIGGER detect_result_dispute_observation"
    )
    revised = replace(
        finished, away_score=2, observed_at=finished.observed_at + timedelta(minutes=11)
    )
    assert sync._store_observation(revised, snapshot_id, fixture_id)
    connection.execute(
        "ALTER TABLE football.product_provider_fixture_observations "
        "ENABLE TRIGGER detect_result_dispute_observation"
    )
    assert _quarantine_state(connection, fixture_id) == (False, True)
    planned = preview(connection)
    assert (planned["to_quarantine"], planned["to_release"]) == (1, 0)
    assert planned["fixtures"][0]["fixture_id"] == str(fixture_id)
    assert planned["fixtures"][0]["forecast_eligible"] is True
    # Preview wrote nothing.
    assert _quarantine_state(connection, fixture_id) == (False, True)
    assert reconcile(connection) == {"QUARANTINED": 1, "RELEASED": 0, "UNCHANGED": 0}
    assert _quarantine_state(connection, fixture_id) == (True, False)
    assert reconcile(connection) == {"QUARANTINED": 0, "RELEASED": 0, "UNCHANGED": 0}


@pytest.mark.parametrize(
    "case",
    [
        "corroborated",
        "no_soccerway",
        "soccerway_disagrees",
        "mapped_newer",
        "repeated_meeting",
        "corroborated_final",
        "final_score_disagrees",
        "alignment_group",
        "foreign_alignment_group",
    ],
)
def test_soccerway_corroborated_kickoff_revision(
    connection: Connection[Any], tmp_path: Path, case: str
) -> None:
    """A stale verified kickoff moves only when Soccerway reports the newer kickoff too."""
    kickoff = datetime(2026, 12, 6, 14, tzinfo=UTC)  # the stale placeholder
    revised = datetime(2026, 12, 5, 20, tzinfo=UTC)  # the confirmed kickoff
    acquired = datetime(2026, 10, 14, tzinfo=UTC)
    api = ProductSync(connection, ApiFootballClient("test"), tmp_path, tmp_path / "models")
    league = {"id": 140, "name": "La Liga", "country": "Spain", "season": 2026}
    raw = json.dumps({"league": league}).encode()
    api_snapshot = api._record_response(
        "leagues-2026", ApiResponse("/leagues", acquired, raw, ({"league": league},), None)
    )
    api._store_competitions(
        [{"league": league, "country": {"name": "Spain"},
          "seasons": [{"year": 2026, "current": True}]}],
        api_snapshot,
        acquired,
    )  # fmt: skip
    competition = stable_id("competition", "api_football", "140")
    home, away = (
        api._team_id({"id": native, "name": name}, "Spain", api_snapshot, acquired)
        for native, name in ((529, "Barcelona"), (538, "Celta Vigo"))
    )

    def snapshot(sync: OperationalProviderSync, name: str, at: datetime) -> UUID:
        body = json.dumps({"name": name, "at": at.isoformat()}).encode()
        return sync._record_response(
            name, PitchApiResponse("test", at, hashlib.sha256(body).hexdigest(), body, {})
        )

    def row(native: str, competition_id: str, teams: tuple[str, str], at: datetime,
            observed: datetime, names: tuple[str, str] = ("Barcelona", "Celta Vigo"),
            score: tuple[int, int] | None = None) -> PitchApiFixture:  # fmt: skip
        return PitchApiFixture(
            provider_match_id=native, provider_competition_id=competition_id,
            provider_home_team_id=teams[0], provider_away_team_id=teams[1],
            home_team_name=names[0], away_team_name=names[1], kickoff_at=at,
            status="SCHEDULED" if score is None else "FINISHED",
            provider_status="scheduled" if score is None else "finished",
            home_score=None if score is None else score[0],
            away_score=None if score is None else score[1],
            minute=None, added_time=None, period=None, source_updated_at=None,
            observed_at=observed, provider_competition_name="La Liga",
        )  # fmt: skip

    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    fotmob_snapshot = snapshot(fotmob, "league-87-2026/2027", acquired)
    _seed_schedule_crosswalks(
        connection, fotmob_snapshot, 87, competition, (8634, home), (9910, away)
    )
    mapped_at = acquired + timedelta(days=60) if case == "mapped_newer" else acquired
    stale = row("5868154", "87", ("8634", "9910"), kickoff, mapped_at)
    fixture = fotmob._create_provider_scoped_fixture(
        stale, fotmob_snapshot, season_label="2026/2027"
    )
    assert fixture is not None
    fotmob._store_observation(stale, fotmob_snapshot, fixture)

    soccerway = OperationalProviderSync(connection, tmp_path, provider_code="soccerway")
    reported = acquired + timedelta(days=45)
    sw_snapshot = snapshot(soccerway, "laliga-fixtures", reported)
    # Soccerway maps only Celta; Barcelona is matched by its canonical name.
    _seed_schedule_crosswalks(
        connection, sw_snapshot, "QVmLl54o", competition, ("8pvUZFhf", away),
        provider_code="soccerway",
    )  # fmt: skip
    final = case in {"corroborated_final", "final_score_disagrees"}
    if case in {"alignment_group", "foreign_alignment_group"}:
        # Soccerway's Barcelona carries another name and no mapping; the competition's
        # schedule alignment records it as a split team voting for the canonical team
        # (#910). A group naming another team proves nothing.
        group = [str(home)] if case == "alignment_group" else [str(uuid4())]
        connection.execute(
            """INSERT INTO football.product_provider_competition_alignments
                   (provider_code,provider_competition_id,candidate_competition_id,status,
                    reason,evidence)
               VALUES ('soccerway','QVmLl54o',%s,'UNRESOLVED','TOO_FEW_ALIGNED_FIXTURES',%s)""",
            (competition, Jsonb({"canonical_competition_id": str(competition),
                                 "canonical_duplicate_team_groups": {"SKbpVP5K": group}})),
        )  # fmt: skip
    sw_names = (
        ("FC Barcelona Catalunya", "Celta Vigo")
        if case in {"alignment_group", "foreign_alignment_group"}
        else ("Barcelona", "Celta Vigo")
    )
    reports = {
        "alignment_group": [revised],
        "foreign_alignment_group": [revised],
        "corroborated_final": [revised],
        "final_score_disagrees": [revised],
        "corroborated": [revised],
        "mapped_newer": [revised],
        "no_soccerway": [],
        "soccerway_disagrees": [revised + timedelta(hours=1)],
        "repeated_meeting": [revised, revised + timedelta(days=3)],
    }[case]
    for index, at in enumerate(reports):
        # The match was played before the rule saw it: Soccerway reports the final.
        sw_score = (4, 0) if case == "final_score_disagrees" else (4, 1)
        report = row(f"YNxo{index}", "QVmLl54o", ("SKbpVP5K", "8pvUZFhf"), at, reported,
                     names=sw_names, score=sw_score if final else None)  # fmt: skip
        soccerway._store_observation(report, sw_snapshot, None)

    pitchapi = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    observed = acquired + timedelta(days=50)
    pitch_snapshot = snapshot(pitchapi, "fixtures-2026-12-05", observed)
    _seed_schedule_crosswalks(
        connection, pitch_snapshot, "l_0ErfuF", competition, ("t_barca", home),
        ("t_celta", away), provider_code="pitchapi",
    )  # fmt: skip
    incoming = row("m_0ntmar", "l_0ErfuF", ("t_barca", "t_celta"), revised, observed,
                   score=(4, 1) if final else None)  # fmt: skip
    # The admission step every sync runs for an unmapped row, with the canonical label
    # the FotMob crosswalk gave the fixture.
    resolved = pitchapi._create_provider_scoped_fixture(
        incoming, pitch_snapshot, season_label="2026"
    )

    reason = connection.execute(
        """SELECT reason FROM football.product_provider_mapping_decisions
           WHERE provider_code='pitchapi' AND provider_match_id='m_0ntmar'
           ORDER BY created_at DESC LIMIT 1"""
    ).fetchone()
    (current,) = connection.execute(
        "SELECT kickoff_at FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()
    if case in {"corroborated", "corroborated_final", "alignment_group"}:
        assert resolved == fixture
        assert reason == ("soccerway_corroborated_kickoff_revision_v1",)
        assert current == revised
        assert api._mapped_match_id("pitchapi", "m_0ntmar") == fixture
        if final:
            # The ingestion step after admission applies the corroborated result.
            pitchapi._store_observation(incoming, pitch_snapshot, fixture)
            pitchapi._update_canonical_fixture(incoming, fixture, pitch_snapshot)
            assert connection.execute(
                """SELECT status, home_score, away_score FROM football.product_fixtures
                   WHERE fixture_id=%s""",
                (fixture,),
            ).fetchone() == ("FINISHED", 4, 1)
        # Replaying the same report changes nothing.
        assert api._mapped_match_id("pitchapi", "m_0ntmar") == fixture
        assert connection.execute(
            """SELECT count(*) FROM football.product_provider_mapping_decisions
               WHERE provider_code='pitchapi' AND disposition='AUTO_ACCEPTED'"""
        ).fetchone() == (1,)
    else:
        assert resolved is None
        assert current == kickoff
        assert reason == ("nearby verified fixture requires occurrence evidence",)
        assert api._mapped_match_id("pitchapi", "m_0ntmar") is None


def test_republished_feed_skips_identity_lock_when_already_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Already-bound and score-only republished feed observations skip IDENTITY_ADMISSION_LOCK."""
    from football.product import operational_provider_sync as ops_sync
    from football.product.historical_backfill import HistoricalBackfillStore
    from football.providers.pitchapi import PitchApiFixture

    from tests.integration.historical_source_fixture import test_snapshot
    from tests.integration.provider_control import admit_provider
    from tests.integration.test_team_identity_correction import seed

    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        seed(connection, tmp_path)
        admit_provider(connection, "soccervital")
        fixture_id, kickoff, snapshot = connection.execute(
            """SELECT f.fixture_id, f.kickoff_at, s.id
               FROM football.product_fixtures f
               CROSS JOIN LATERAL (
                   SELECT s.id FROM football.source_snapshots s
                   JOIN football.providers p ON p.id = s.provider_id AND p.code = 'api_football'
                   ORDER BY s.acquired_at DESC LIMIT 1
               ) s
               LIMIT 1"""
        ).fetchone()
        sv_store = HistoricalBackfillStore(connection, "soccervital", "SoccerVital", "test-v1")
        sv_snapshot = test_snapshot(
            sv_store,
            tmp_path,
            source_identity="soccervital/test",
            source_revision="test",
            acquired_at=kickoff,
            manifest_path="raw/soccervital.json",
            payload=b"{}",
        )
        af_match_id = "1557418"
        connection.execute(
            """INSERT INTO football.match_provider_mappings
               (match_id, provider_id, provider_match_id, valid_from, first_seen_at,
                last_seen_at, mapping_method, mapping_confidence, source_snapshot_id)
               SELECT %s, id, %s, %s, %s, %s, 'deterministic', 1, %s
               FROM football.providers WHERE code = 'api_football'""",
            (fixture_id, af_match_id, kickoff, kickoff, kickoff, snapshot),
        )
        connection.execute(
            """INSERT INTO football.product_provider_fixture_observations
               (semantic_sha256, provider_code, provider_match_id, provider_competition_id,
                provider_home_team_id, provider_away_team_id,
                provider_home_team_name, provider_away_team_name,
                kickoff_at, provider_status, canonical_status, observed_at, last_fetched_at,
                stale_after, source_snapshot_id)
               VALUES (repeat('a', 64), 'api_football', %s, '39', '55', '40',
                       'Brentford FC', 'Liverpool FC', %s, 'NS', 'SCHEDULED', %s, %s, %s, %s)""",
            (af_match_id, kickoff, kickoff, kickoff, kickoff + timedelta(hours=1), snapshot),
        )
        lock_calls: list[object] = []
        original_acquire = ops_sync.acquire_locks

        def spy_acquire(executor: Any, requests: Any) -> None:
            lock_calls.append(tuple(requests))
            original_acquire(executor, requests)

        monkeypatch.setattr(ops_sync, "acquire_locks", spy_acquire)
        obs = PitchApiFixture(
            provider_match_id=str(af_match_id),
            provider_competition_id="comp",
            provider_home_team_id="h",
            provider_away_team_id="a",
            home_team_name="Brentford FC",
            away_team_name="Liverpool FC",
            kickoff_at=kickoff,
            status="SCHEDULED",
            provider_status="NS",
            home_score=None,
            away_score=None,
            minute=None,
            added_time=None,
            period=None,
            source_updated_at=None,
            observed_at=kickoff,
            provider_competition_name="Premier League",
            result_score_basis="REGULATION_90",
        )
        sync = OperationalProviderSync(connection, tmp_path, provider_code="soccervital")
        # First resolution writes the new binding -> acquires IDENTITY_ADMISSION_LOCK once.
        assert sync._resolve_fixture(obs, sv_snapshot) == fixture_id
        assert len(lock_calls) == 1
        # Second resolution sees identical binding -> zero lock acquisitions.
        lock_calls.clear()
        assert sync._resolve_fixture(obs, sv_snapshot) == fixture_id
        assert lock_calls == []
        # score_only resolution -> zero lock acquisitions.
        score_sync = OperationalProviderSync(
            connection, tmp_path, provider_code="soccervital", score_only=True
        )
        assert score_sync._resolve_fixture(obs, sv_snapshot) == fixture_id
        assert lock_calls == []
