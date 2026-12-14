from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.api_football import ApiFootballClient, ApiResponse
from football.product.domain import (
    MODEL_ARTIFACT_PATH,
    forecast_history_window,
    forecast_input_sha,
    sha256_json,
    stable_id,
)
from football.product.football_data_org import FootballDataOrgClient, FootballDataResponse
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_backfill import (
    HistoricalBackfillStore,
    HistoricalMatch,
    date_only_timestamp,
)
from football.product.historical_manifest import publish_manifest
from football.product.identity_admission import admit_provider_mappings
from football.product.sync import PRODUCT_FORECAST_ALGORITHM_VERSION, ProductSync
from psycopg import Connection

from tests.integration.historical_source_fixture import test_snapshot as _test_snapshot

DATABASE_URL = os.environ["TEST_DATABASE_URL"]
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _first(row: Any | None) -> Any:
    assert row is not None
    return row[0]


def test_fallback_history_registers_native_competition_and_retries_without_duplicates(
    tmp_path: Path,
) -> None:
    catalogue = {
        "league": {"id": 40, "name": "Championship", "type": "League"},
        "country": {"name": "England"},
        "seasons": [{"year": 2024, "current": True}],
    }
    raw = json.dumps(
        {"competition": {"id": 2016, "code": "ELC", "name": "Championship"}, "matches": []}
    ).encode()
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        now = _first(c.execute("SELECT clock_timestamp()").fetchone())
        product = ProductSync(
            c,
            ApiFootballClient("retained-only"),
            tmp_path,
            MODEL_ARTIFACT_PATH,
            FootballDataOrgClient("test-token", transport=lambda *_args: raw),
        )
        api_raw = json.dumps({"response": [catalogue]}).encode()
        source = product._record_response(
            "test-fallback-catalogue", ApiResponse("/leagues", now, api_raw, (catalogue,), None)
        )
        product._store_competitions([catalogue], source, now)
        admit_provider_mappings(c, tmp_path, "api_football", source)

        first = product._football_data_org_history(40, 2024)
        assert first is not None and first[2] == 0
        decisions = admit_provider_mappings(c, tmp_path, "football_data_org", first[0])
        mapping = c.execute(
            """SELECT m.id,m.competition_id,m.provider_competition_id,m.source_snapshot_id,
                      football.product_mapping_trusted('competition',m.id,m.competition_id)
               FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE p.code='football_data_org' AND m.provider_competition_id='ELC'
                 AND m.valid_to IS NULL"""
        ).fetchall()
        assert len(mapping) == 1
        assert mapping[0][1:] == (
            stable_id("competition", "api_football", "40"),
            "ELC",
            first[0],
            True,
        )
        assert [decision["disposition"] for decision in decisions] == ["CROSSWALK"]
        assert (
            tmp_path
            / _first(
                c.execute(
                    "SELECT manifest_path FROM football.source_snapshots WHERE id=%s", (first[0],)
                ).fetchone()
            )
        ).read_bytes() == raw

        second = product._football_data_org_history(40, 2024)
        assert second is not None and second[0] == first[0] and second[2] == 0
        assert c.execute(
            """SELECT count(*) FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE p.code='football_data_org' AND m.provider_competition_id='ELC'
                 AND m.valid_to IS NULL"""
        ).fetchone() == (1,)


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(DATABASE_URL) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


@pytest.mark.parametrize("duration", ["REGULAR", "EXTRA_TIME", "PENALTY_SHOOTOUT", None])
def test_fallback_history_requires_regulation_score(
    tmp_path: Path, connection: Connection[Any], duration: str | None
) -> None:
    competition = uuid4()
    connection.execute("INSERT INTO football.competitions(id) VALUES (%s)", (competition,))
    acquired = _first(connection.execute("SELECT clock_timestamp()").fetchone())
    connection.execute(
        """INSERT INTO football.product_competitions (
            competition_id,name,country,continent,competition_type,season_label,
            availability_status,source_roles,updated_at)
           VALUES (%s,'Regulation cup','England','Europe','CUP','2024',
                   'NOT_ENOUGH_HISTORY','{}'::jsonb,%s)""",
        (competition, acquired),
    )
    row = {
        "id": 1880000001,
        "status": "FINISHED",
        "utcDate": "2024-09-17T19:00:00Z",
        "homeTeam": {"id": 1880000002, "name": "Regulation home"},
        "awayTeam": {"id": 1880000003, "name": "Regulation away"},
        "score": {"duration": duration, "fullTime": {"home": 2, "away": 1}},
    }
    raw = json.dumps({"matches": [row]}).encode()
    response = FootballDataResponse("/competitions/CL/matches", acquired, raw, (row,))
    sync = ProductSync(
        connection, ApiFootballClient("retained-only"), tmp_path, MODEL_ARTIFACT_PATH
    )
    snapshot = sync._record_fallback_response(f"test-regulation-{duration}", response)

    stored = sync._store_fallback_history([row], competition, 2024, snapshot, acquired)

    assert stored == int(duration == "REGULAR")
    assert (
        _first(
            connection.execute(
                "SELECT count(*) FROM football.product_team_match_history "
                "WHERE source_snapshot_id=%s",
                (snapshot,),
            ).fetchone()
        )
        == stored
    )
    assert (
        tmp_path
        / _first(
            connection.execute(
                "SELECT manifest_path FROM football.source_snapshots WHERE id=%s", (snapshot,)
            ).fetchone()
        )
    ).read_bytes() == raw
    assert sync._store_fallback_history([row], competition, 2024, snapshot, acquired) == 0


def _rolling_csv_source(connection, store, root, payload):
    path = "mmz4281/2627/Latest_Results.csv"
    digest = hashlib.sha256(payload).hexdigest()
    observed_at = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    manifest = publish_manifest(
        root,
        provider="football_data_uk",
        source_identity=path,
        source_revision=digest,
        acquired_at=observed_at,
        resources=[(path, f"rolling/{digest}.csv", payload)],
    )
    snapshot = store.ensure_snapshot(
        source_identity=path,
        source_revision=digest,
        acquired_at=observed_at,
        manifest_path=manifest,
    )
    store.record_resource(
        snapshot_id=snapshot,
        provider_path=path,
        payload=payload,
        media_type="text/csv",
        acquired_at=observed_at,
    )
    rows = parse_csv_resource(payload, source_path=path, season="2026-2027")
    return snapshot, observed_at, rows


def test_rolling_versions_reuse_exact_fixtures_and_preserve_legacy_rows(connection, tmp_path):
    from football.history.fixture_identity import load_canonical_history

    header = "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"
    first = "E0,01/10/2026,Rolling Home,Rolling Away,2,1\n"
    second = "E0,02/10/2026,Other Home,Other Away,0,0\n"
    store = HistoricalBackfillStore(
        connection, "football_data_uk", "Football-Data.co.uk", "test-rolling", data_root=tmp_path
    )
    original, known, rows = _rolling_csv_source(
        connection, store, tmp_path, (header + first).encode()
    )
    legacy_id = "mmz4281/2627/Latest_Results.csv#2"
    assert (
        store.import_match(replace(rows[0], provider_match_id=legacy_id), original, known)
        == "inserted"
    )
    assert store.import_match(rows[0], original, known) == "existing"
    admit_provider_mappings(connection, tmp_path, "football_data_uk", original)
    cutoff = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    prior_history = connection.execute(
        "SELECT to_jsonb(h) FROM football.product_eligible_history_at(%s) h", (cutoff,)
    ).fetchall()
    assert len(prior_history) == 1
    prior_mapping = connection.execute(
        "SELECT to_jsonb(m) FROM football.match_provider_mappings m WHERE provider_match_id=%s",
        (legacy_id,),
    ).fetchone()
    prior_decisions = connection.execute(
        "SELECT to_jsonb(d) FROM football.product_match_history_decisions d ORDER BY decision_id"
    ).fetchall()
    changed, later, reordered = _rolling_csv_source(
        connection, store, tmp_path, (header + second + first).encode()
    )
    assert [store.import_match(row, changed, later) for row in reordered] == [
        "inserted",
        "existing",
    ]
    assert [store.import_match(row, changed, later) for row in reordered] == [
        "existing",
        "existing",
    ]
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history"
    ).fetchone() == (2,)
    assert (
        connection.execute(
            "SELECT to_jsonb(m) FROM football.match_provider_mappings m WHERE provider_match_id=%s",
            (legacy_id,),
        ).fetchone()
        == prior_mapping
    )
    assert connection.execute(
        "SELECT match_id FROM football.match_provider_mappings WHERE provider_match_id=%s",
        (reordered[1].provider_match_id,),
    ).fetchone() == (UUID(prior_mapping[0]["match_id"]),)
    assert (
        connection.execute(
            "SELECT to_jsonb(h) FROM football.product_eligible_history_at(%s) h", (cutoff,)
        ).fetchall()
        == prior_history
    )
    decisions = connection.execute(
        "SELECT to_jsonb(d) FROM football.product_match_history_decisions d"
    ).fetchall()
    assert all(row in decisions for row in prior_decisions)
    history = load_canonical_history(connection)
    assert len(history) == 2
    for row in history:
        assert all(item.provider_path == reordered[0].source_path for item in row.provider_evidence)
        assert all(item.resource_sha256 for item in row.provider_evidence)


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        ("E0,01/10/2026,Rolling Home,Rolling Away,3,1\n", "conflict"),
        ("E0,01/10/2026,Rolling Away,Rolling Home,1,2\n", "identity_conflict"),
        ("E0,01/10/2026,Rolling Home,Third Away,2,1\n", "identity_conflict"),
    ],
)
def test_rolling_versions_hold_score_orientation_and_schedule_conflicts(
    connection, tmp_path, replacement, expected
):
    header = "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"
    store = HistoricalBackfillStore(
        connection, "football_data_uk", "Football-Data.co.uk", "test-rolling", data_root=tmp_path
    )
    snapshot, known, rows = _rolling_csv_source(
        connection,
        store,
        tmp_path,
        (header + "E0,01/10/2026,Rolling Home,Rolling Away,2,1\n").encode(),
    )
    assert store.import_match(rows[0], snapshot, known) == "inserted"
    previous = connection.execute(
        "SELECT to_jsonb(h) FROM football.product_team_match_history h"
    ).fetchall()
    corrected, later, corrections = _rolling_csv_source(
        connection, store, tmp_path, (header + replacement).encode()
    )
    assert store.import_match(corrections[0], corrected, later) == expected
    assert (
        connection.execute(
            "SELECT to_jsonb(h) FROM football.product_team_match_history h"
        ).fetchall()
        == previous
    )


def test_bulk_sources_do_not_merge_matching_names_without_crosswalk(
    tmp_path: Path,
    connection: Connection[Any],
) -> None:
    observed_at = datetime(2026, 9, 30, tzinfo=UTC)
    openfootball = HistoricalBackfillStore(
        connection, "openfootball", "OpenFootball", "test-open-v1"
    )
    football_data = HistoricalBackfillStore(
        connection, "football_data_uk", "Football-Data.co.uk", "test-fd-v1"
    )
    open_snapshot = _test_snapshot(
        openfootball,
        tmp_path,
        source_identity="test/openfootball",
        source_revision="a" * 40,
        acquired_at=observed_at,
        manifest_path="openfootball/test/catalog.json",
    )
    data_snapshot = _test_snapshot(
        football_data,
        tmp_path,
        source_identity="test/football-data.csv",
        source_revision="b" * 64,
        acquired_at=observed_at,
        manifest_path="football_data_uk/test.csv",
    )
    source_match = HistoricalMatch(
        provider_match_id="2025-26/test.1.json#1",
        provider_competition_id="test.1",
        competition_name="Test Premier Division 2025/26",
        country="Testland",
        division=1,
        season="2025-2026",
        home_team_id="Home FC",
        home_team_name="Home FC",
        away_team_id="Away FC",
        away_team_name="Away FC",
        kickoff_at=datetime(2026, 1, 10, 15, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=2,
        away_goals=1,
        source_path="2025-26/test.1.json",
    )

    assert openfootball.import_match(source_match, open_snapshot, observed_at) == "inserted"
    second_source = replace(
        source_match,
        provider_match_id="archive/2526/TEST.csv#2",
        provider_competition_id="TEST",
        competition_name="Test Premier Division",
        home_team_id="Home",
        away_team_id="Away",
        source_path="archive/2526/TEST.csv",
    )
    assert football_data.import_match(second_source, data_snapshot, observed_at) == "inserted"
    assert (
        football_data.import_match(
            replace(second_source, provider_match_id="archive/2526/TEST.csv#3", home_goals=1),
            data_snapshot,
            observed_at,
        )
        == "conflict"
    )

    with connection.cursor() as cursor:
        historical_matches = _first(
            cursor.execute(
                """
            SELECT count(*) FROM football.product_team_match_history
            WHERE source_snapshot_id = %s
            """,
                (open_snapshot,),
            ).fetchone()
        )
        provider_match_count = _first(
            cursor.execute(
                """
            SELECT count(*)
            FROM football.match_provider_mappings mapping
            JOIN football.providers provider ON provider.id = mapping.provider_id
            WHERE provider.code IN ('openfootball', 'football_data_uk')
              AND mapping.provider_match_id IN (
                '2025-26/test.1.json#1',
                'archive/2526/TEST.csv#2',
                'archive/2526/TEST.csv#3'
              )
            """,
            ).fetchone()
        )
        conflicts = _first(
            cursor.execute(
                """
            SELECT count(*) FROM football.product_source_result_conflicts
            WHERE incoming_snapshot_id = %s
            """,
                (data_snapshot,),
            ).fetchone()
        )
        canonical_score = cursor.execute(
            """
            SELECT home_goals, away_goals FROM football.product_team_match_history
            WHERE source_snapshot_id = %s
            """,
            (open_snapshot,),
        ).fetchone()

    assert historical_matches == 1
    assert provider_match_count == 3
    assert conflicts == 1
    assert canonical_score == (2, 1)


def test_bulk_ingestion_quarantines_team_timestamp_conflict(
    tmp_path: Path,
    connection: Connection[Any],
) -> None:
    observed_at = datetime(2026, 10, 9, tzinfo=UTC)
    store = HistoricalBackfillStore(
        connection, "openfootball", "OpenFootball", "identity-guard-test-v1"
    )
    snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/identity-guard",
        source_revision="f" * 40,
        acquired_at=observed_at,
        manifest_path="openfootball/test/identity-guard.json",
    )
    first = HistoricalMatch(
        provider_match_id="identity-guard-1",
        provider_competition_id="guard.1",
        competition_name="Guard League",
        country="Testland",
        division=1,
        season="2026",
        home_team_id="Guard Home",
        home_team_name="Guard Home",
        away_team_id="Guard Away One",
        away_team_name="Guard Away One",
        kickoff_at=datetime(2026, 8, 1, 15, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=1,
        away_goals=0,
        source_path="2026/guard.1.json",
    )
    assert store.import_match(first, snapshot, observed_at) == "inserted"
    conflict = replace(
        first,
        provider_match_id="identity-guard-2",
        away_team_id="Guard Away Two",
        away_team_name="Guard Away Two",
    )
    assert store.import_match(conflict, snapshot, observed_at) == "identity_conflict"

    with connection.cursor() as cursor:
        history_count = _first(
            cursor.execute(
                """
                SELECT count(*) FROM football.product_team_match_history
                WHERE source_snapshot_id = %s
                """,
                (snapshot,),
            ).fetchone()
        )
        conflict_count = _first(
            cursor.execute(
                """
                SELECT count(*) FROM football.fixture_identity_ingestion_conflicts
                WHERE source_snapshot_id = %s
                """,
                (snapshot,),
            ).fetchone()
        )

    assert history_count == 1
    assert conflict_count == 1


def test_verified_team_crosswalk_uses_stable_canonical_identity(
    tmp_path: Path,
    connection: Connection[Any],
) -> None:
    observed_at = datetime(2026, 10, 4, tzinfo=UTC)
    store = HistoricalBackfillStore(connection, "openfootball", "OpenFootball", "test-open-v1")
    snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/explicit-team-crosswalk",
        source_revision="e" * 40,
        acquired_at=observed_at,
        manifest_path="openfootball/test/explicit-team-crosswalk.json",
    )
    match = HistoricalMatch(
        provider_match_id="explicit-team-crosswalk-1",
        provider_competition_id="en.1",
        competition_name="Premier League",
        country="England",
        division=1,
        season="2026-2027",
        home_team_id="Hull City AFC",
        home_team_name="Hull City AFC",
        away_team_id="Crosswalk Opponent",
        away_team_name="Crosswalk Opponent",
        kickoff_at=datetime(2026, 9, 1, 15, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=1,
        away_goals=0,
        source_path="2026-27/en.1.json",
    )

    assert store.import_match(match, snapshot, observed_at) == "inserted"

    canonical_team_id = stable_id("team", "football_data_org", "322")
    with connection.cursor() as cursor:
        alias = cursor.execute(
            """
            SELECT team_id FROM football.product_team_aliases
            WHERE provider_code = 'openfootball'
              AND provider_team_id = 'Hull City AFC'
            """
        ).fetchone()
        mapping = cursor.execute(
            """
            SELECT mapping.team_id, mapping.mapping_method
            FROM football.team_provider_mappings mapping
            JOIN football.providers provider ON provider.id = mapping.provider_id
            WHERE provider.code = 'openfootball'
              AND mapping.provider_team_id = 'Hull City AFC'
              AND mapping.valid_to IS NULL
            """
        ).fetchone()

    assert alias == (canonical_team_id,)
    assert mapping == (canonical_team_id, "explicit_crosswalk")


def test_backfill_history_unlocks_missing_forecast(
    tmp_path: Path, connection: Connection[Any]
) -> None:
    observed_at = datetime(2026, 9, 30, tzinfo=UTC)
    store = HistoricalBackfillStore(connection, "openfootball", "OpenFootball", "test-open-v1")
    snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/forecast-unlock",
        source_revision="c" * 40,
        acquired_at=observed_at,
        manifest_path="2026/en.9.json",
        payload=json.dumps(
            {
                "matches": [
                    {"date": "2026-08-01", "team1": name, "team2": other, "score": {"ft": [2, 1]}}
                    for index in range(10)
                    for name, other in (
                        ("Forecast Home FC", f"Away Opponent {index}"),
                        (f"Home Opponent {index}", "Forecast Away FC"),
                    )
                ]
                + [
                    {
                        "date": "2026-08-20",
                        "team1": "Unrelated Home FC",
                        "team2": "Unrelated Away FC",
                        "score": {"ft": [1, 0]},
                    }
                ]
            }
        ).encode(),
    )

    def import_pair(index: int) -> None:
        kickoff = datetime(2026, 8, 1, 12, tzinfo=UTC) + timedelta(days=index)
        for side in ("home", "away"):
            home_name = "Forecast Home FC" if side == "home" else f"Home Opponent {index}"
            away_name = f"Away Opponent {index}" if side == "home" else "Forecast Away FC"
            result = store.import_match(
                HistoricalMatch(
                    provider_match_id=f"forecast-unlock-{side}-{index}",
                    provider_competition_id="en.9",
                    competition_name="Forecast Test League 2026",
                    country="England",
                    division=1,
                    season="2026",
                    home_team_id=home_name,
                    home_team_name=home_name,
                    away_team_id=away_name,
                    away_team_name=away_name,
                    kickoff_at=kickoff,
                    kickoff_precision="EXACT",
                    home_goals=2,
                    away_goals=1,
                    source_path="2026/en.9.json",
                ),
                snapshot,
                observed_at,
            )
            assert result == "inserted"

    for index in range(9):
        import_pair(index)
    assert (
        store.import_match(
            HistoricalMatch(
                provider_match_id="forecast-unlock-unrelated",
                provider_competition_id="en.9",
                competition_name="Forecast Test League 2026",
                country="England",
                division=1,
                season="2026",
                home_team_id="Unrelated Home FC",
                home_team_name="Unrelated Home FC",
                away_team_id="Unrelated Away FC",
                away_team_name="Unrelated Away FC",
                kickoff_at=datetime(2026, 8, 20, 12, tzinfo=UTC),
                kickoff_precision="EXACT",
                home_goals=1,
                away_goals=0,
                source_path="2026/en.9.json",
            ),
            snapshot,
            observed_at,
        )
        == "inserted"
    )

    admit_provider_mappings(connection, tmp_path, "openfootball")
    future_kickoff = datetime.now(UTC) + timedelta(days=2)
    with connection.cursor() as cursor:
        competition_id = _first(
            cursor.execute(
                """
            SELECT competition_id FROM football.competition_provider_mappings mapping
            JOIN football.providers provider ON provider.id = mapping.provider_id
            WHERE provider.code = 'openfootball'
              AND mapping.provider_competition_id = 'en.9'
            """
            ).fetchone()
        )
        home_id = _first(
            cursor.execute(
                """
            SELECT team_id FROM football.product_team_aliases
            WHERE provider_code = 'openfootball' AND provider_team_id = 'Forecast Home FC'
            """
            ).fetchone()
        )
        away_id = _first(
            cursor.execute(
                """
            SELECT team_id FROM football.product_team_aliases
            WHERE provider_code = 'openfootball' AND provider_team_id = 'Forecast Away FC'
            """
            ).fetchone()
        )
        season_id = stable_id("season", competition_id, "2026")
        fixture_id = stable_id("forecast-unlock-fixture", competition_id, home_id, away_id)
        cursor.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fixture_id, competition_id, season_id),
        )
        cursor.execute(
            """
            INSERT INTO football.product_fixtures (
                fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                status, forecast_availability, updated_at
            ) VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', %s)
            """,
            (
                fixture_id,
                competition_id,
                home_id,
                away_id,
                future_kickoff,
                observed_at,
            ),
        )

    product = ProductSync(
        connection,
        ApiFootballClient("stored-data-only"),
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )
    # Each work batch has its own transaction lock lifetime. Keep the initial
    # insufficient-history assertions without retaining its completed work locks.
    with connection.transaction(force_rollback=True):
        before_tenth = product.refresh_pending_forecasts()
        assert before_tenth["forecasts_created"] == 0
        assert connection.execute(
            "SELECT forecast_availability FROM football.product_fixtures WHERE fixture_id = %s",
            (fixture_id,),
        ).fetchone() == ("NOT_ENOUGH_HISTORY",)
    import_pair(9)
    admit_provider_mappings(connection, tmp_path, "openfootball")
    forecast_knowledge_cutoff = _first(connection.execute("SELECT clock_timestamp()").fetchone())
    relevant_history = product._history_before(
        future_kickoff, home_id, away_id, knowledge_cutoff=forecast_knowledge_cutoff
    )
    batched_history = product._batch_history(
        [(fixture_id, home_id, away_id, future_kickoff)], forecast_knowledge_cutoff
    )
    assert (
        product._target_history(batched_history, home_id, away_id, future_kickoff)
        == relevant_history
    )
    legacy_id = stable_id("forecast-unlock-legacy", fixture_id)
    legacy_time = forecast_knowledge_cutoff - timedelta(minutes=1)
    connection.execute(
        """INSERT INTO football.product_forecasts (
               forecast_id, semantic_sha256, fixture_id, model_label,
               model_algorithm_version, model_artifact_sha256, created_at,
               football_cutoff, knowledge_cutoff, knowledge_mode,
               expected_home_goals, expected_away_goals, probabilities,
               score_matrix, payload_sha256, publication_mode, forecast_horizon,
               predictive_input_snapshot_sha256, context_snapshot_sha256,
               revision_reason_codes, new_information_ids)
           VALUES (%s,%s,%s,'MVP_FORECAST','transferable-rolling-goals-poisson-v1',
                   %s,%s,%s,%s,'bitemporal',1.2,1.1,'{}','[]',%s,
                   'MVP_OWNER_AUTHORIZED','24H',%s,%s,'["INITIAL_FORECAST"]','[]')""",
        (
            legacy_id,
            "a" * 64,
            fixture_id,
            hashlib.sha256((PROJECT_ROOT / MODEL_ARTIFACT_PATH).read_bytes()).hexdigest(),
            legacy_time,
            legacy_time,
            legacy_time,
            "b" * 64,
            "c" * 64,
            "d" * 64,
        ),
    )
    legacy_row = connection.execute(
        "SELECT to_jsonb(f) FROM football.product_forecasts f WHERE forecast_id = %s",
        (legacy_id,),
    ).fetchone()
    prior_input_id = stable_id("forecast-unlock-rolling-input", fixture_id)
    prior_window = forecast_history_window(relevant_history, future_kickoff, home_id, away_id)
    assert prior_window is not None
    prior_input_sha = forecast_input_sha(fixture_id, future_kickoff, home_id, away_id, prior_window)
    prior_semantic_sha = sha256_json(
        {
            "fixture_id": str(fixture_id),
            "artifact_sha256": hashlib.sha256(
                (PROJECT_ROOT / MODEL_ARTIFACT_PATH).read_bytes()
            ).hexdigest(),
            "predictive_input_snapshot_sha256": prior_input_sha,
        }
    )
    connection.execute(
        """INSERT INTO football.product_forecasts (
               forecast_id,semantic_sha256,fixture_id,model_label,model_algorithm_version,
               model_artifact_sha256,created_at,football_cutoff,knowledge_cutoff,knowledge_mode,
               expected_home_goals,expected_away_goals,probabilities,score_matrix,payload_sha256,
               publication_mode,forecast_horizon,supersedes_forecast_id,
               predictive_input_snapshot_sha256,context_snapshot_sha256,revision_reason_codes,
               new_information_ids,score_matrix_version)
           SELECT %s,%s,fixture_id,model_label,%s,model_artifact_sha256,
                  created_at + interval '1 second',football_cutoff + interval '1 second',
                  knowledge_cutoff + interval '1 second',
                  knowledge_mode,expected_home_goals,expected_away_goals,probabilities,
                  score_matrix,payload_sha256,publication_mode,forecast_horizon,
                  %s,%s,context_snapshot_sha256,revision_reason_codes,new_information_ids,NULL
           FROM football.product_forecasts WHERE forecast_id = %s""",
        (
            prior_input_id,
            prior_semantic_sha,
            PRODUCT_FORECAST_ALGORITHM_VERSION,
            legacy_id,
            prior_input_sha,
            legacy_id,
        ),
    )
    prior_input_row = connection.execute(
        "SELECT to_jsonb(f) FROM football.product_forecasts f WHERE forecast_id = %s",
        (prior_input_id,),
    ).fetchone()
    pending_before = connection.execute(
        """SELECT generation, completed_generation
           FROM football.product_forecast_refresh_work WHERE fixture_id = %s""",
        (fixture_id,),
    ).fetchone()
    assert pending_before is not None and pending_before[0] > pending_before[1]
    missing_artifact = ProductSync(
        connection, ApiFootballClient("stored-data-only"), tmp_path, tmp_path / "missing.json"
    )
    with pytest.raises(FileNotFoundError), connection.transaction():
        missing_artifact.refresh_pending_forecasts()
    assert (
        connection.execute(
            """SELECT generation, completed_generation
           FROM football.product_forecast_refresh_work WHERE fixture_id = %s""",
            (fixture_id,),
        ).fetchone()
        == pending_before
    )
    refresh = product.refresh_pending_forecasts()

    with connection.cursor() as cursor:
        availability = _first(
            cursor.execute(
                "SELECT forecast_availability FROM football.product_fixtures WHERE fixture_id = %s",
                (fixture_id,),
            ).fetchone()
        )
        forecast_count = _first(
            cursor.execute(
                "SELECT count(*) FROM football.product_forecasts WHERE fixture_id = %s",
                (fixture_id,),
            ).fetchone()
        )
        probabilities = _first(
            cursor.execute(
                """SELECT probabilities FROM football.product_forecasts
                   WHERE fixture_id = %s AND model_algorithm_version = %s
                     AND score_matrix_version = 'compact-buckets-v2'""",
                (fixture_id, PRODUCT_FORECAST_ALGORITHM_VERSION),
            ).fetchone()
        )

    assert refresh == {
        "forecasts_created": 1,
        "fixtures_processed": 1,
        "fixtures_pending": 0,
    }
    assert len(relevant_history) == 20
    assert all(
        home_id in (match.home_team_id, match.away_team_id)
        or away_id in (match.home_team_id, match.away_team_id)
        for match in relevant_history
    )
    assert availability == "FORECAST_AVAILABLE"
    assert forecast_count == 3
    assert connection.execute(
        """SELECT supersedes_forecast_id, revision_reason_codes
           FROM football.product_forecasts WHERE fixture_id = %s
             AND model_algorithm_version = %s
                     AND score_matrix_version = 'compact-buckets-v2'""",
        (fixture_id, PRODUCT_FORECAST_ALGORITHM_VERSION),
    ).fetchone() == (prior_input_id, ["SERIALIZATION_CONTRACT_CHANGED"])
    assert (
        connection.execute(
            "SELECT to_jsonb(f) FROM football.product_forecasts f WHERE forecast_id = %s",
            (legacy_id,),
        ).fetchone()
        == legacy_row
    )
    assert (
        connection.execute(
            "SELECT to_jsonb(f) FROM football.product_forecasts f WHERE forecast_id = %s",
            (prior_input_id,),
        ).fetchone()
        == prior_input_row
    )
    assert probabilities["total_over_1_5"] >= probabilities["total_over_2_5"]
    assert probabilities["total_under_3_5"] >= probabilities["total_under_2_5"]
    connection.execute(
        """UPDATE football.product_team_match_history SET home_goals = 3
           WHERE source_snapshot_id = %s AND home_team_id NOT IN (%s, %s)
             AND away_team_id NOT IN (%s, %s)""",
        (snapshot, home_id, away_id, home_id, away_id),
    )
    assert product.refresh_pending_forecasts()["fixtures_processed"] == 0
    assert product.refresh_forecasts() == 0
    assert connection.execute(
        "SELECT count(*) FROM football.product_forecasts WHERE fixture_id = %s", (fixture_id,)
    ).fetchone() == (3,)
    connection.execute("UPDATE football.team_provider_mappings SET mapping_confidence = 0.5")
    assert (
        product._history_before(
            future_kickoff,
            home_id,
            away_id,
            knowledge_cutoff=_first(connection.execute("SELECT clock_timestamp()").fetchone()),
        )
        == []
    )
    assert (
        product._history_before(
            future_kickoff, home_id, away_id, knowledge_cutoff=forecast_knowledge_cutoff
        )
        == relevant_history
    )
    assert connection.execute(
        """SELECT probabilities FROM football.product_forecasts
           WHERE fixture_id = %s AND model_algorithm_version = %s
                     AND score_matrix_version = 'compact-buckets-v2'""",
        (fixture_id, PRODUCT_FORECAST_ALGORITHM_VERSION),
    ).fetchone() == (probabilities,)
    connection.execute(
        """UPDATE football.product_fixtures
           SET kickoff_at = clock_timestamp() - interval '1 millisecond'
           WHERE fixture_id = %s""",
        (fixture_id,),
    )
    assert product.refresh_forecasts(forecast_knowledge_cutoff) == 0
    assert connection.execute(
        "SELECT count(*) FROM football.product_forecasts WHERE fixture_id = %s", (fixture_id,)
    ).fetchone() == (3,)


def test_fixture_sync_does_not_reassign_provider_aliases_by_name(
    connection: Connection[Any], tmp_path: Path
) -> None:
    observed_at = datetime(2026, 10, 3, 6, tzinfo=UTC)
    sync = ProductSync(
        connection,
        ApiFootballClient("test"),
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )
    api_snapshot = sync._record_response(
        "fixtures-2026-10-10",
        ApiResponse("/fixtures", observed_at, b"{}", (), None),
    )
    competition_id = sync._competition_id("39", api_snapshot)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO football.product_competitions (
                competition_id, name, country, continent, division, competition_type,
                season_label, fixtures_available, results_available, standings_available,
                h2h_available, forecast_available, xg_available, team_stats_available,
                availability_status, source_roles, updated_at
            ) VALUES (
                %s, 'Premier League', 'England', 'Europe', 1, 'LEAGUE', '2026',
                true, false, false, false, false, false, false,
                'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
            )
            """,
            (competition_id, observed_at),
        )

    store = HistoricalBackfillStore(
        connection, "football_data_uk", "Football-Data.co.uk", "test-v1"
    )
    history_snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/premier-league.csv",
        source_revision="d" * 64,
        acquired_at=observed_at,
        manifest_path="football_data_uk/test/premier-league.csv",
    )
    for index in range(10):
        kickoff = datetime(2026, 8, 1, 12, tzinfo=UTC) + timedelta(days=index)
        for side in ("home", "away"):
            home_name = "Canonical Home FC" if side == "home" else f"Home Opponent {index}"
            away_name = f"Away Opponent {index}" if side == "home" else "Canonical Away FC"
            assert (
                store.import_match(
                    HistoricalMatch(
                        provider_match_id=f"history-{side}-{index}",
                        provider_competition_id="E0",
                        competition_name="Premier League",
                        country="England",
                        division=1,
                        season="2026-2027",
                        home_team_id=home_name,
                        home_team_name=home_name,
                        away_team_id=away_name,
                        away_team_name=away_name,
                        kickoff_at=kickoff,
                        kickoff_precision="EXACT",
                        home_goals=2,
                        away_goals=1,
                        source_path="test/premier-league.csv",
                    ),
                    history_snapshot,
                    observed_at,
                )
                == "inserted"
            )

    with connection.cursor() as cursor:
        canonical_home_id = _first(
            cursor.execute(
                """
                SELECT team_id FROM football.product_team_aliases
                WHERE provider_code = 'football_data_uk'
                  AND provider_team_id = 'Canonical Home FC'
                """
            ).fetchone()
        )
        canonical_away_id = _first(
            cursor.execute(
                """
                SELECT team_id FROM football.product_team_aliases
                WHERE provider_code = 'football_data_uk'
                  AND provider_team_id = 'Canonical Away FC'
                """
            ).fetchone()
        )
        duplicate_home_id = stable_id("team", "api_football", "1001")
        duplicate_away_id = stable_id("team", "api_football", "1002")
        for team_id, provider_team_id, name in (
            (duplicate_home_id, "1001", "Canonical Home FC"),
            (duplicate_away_id, "1002", "Canonical Away FC"),
        ):
            cursor.execute(
                "INSERT INTO football.teams (id, entity_kind) VALUES (%s, 'club')",
                (team_id,),
            )
            cursor.execute(
                """
                INSERT INTO football.product_teams (team_id, name, country, updated_at)
                VALUES (%s, %s, 'England', %s)
                """,
                (team_id, name, observed_at),
            )
            cursor.execute(
                """
                INSERT INTO football.product_team_aliases (
                    provider_code, provider_team_id, normalized_name, country, team_id
                ) VALUES ('api_football', %s, %s, 'England', %s)
                """,
                (provider_team_id, name.casefold(), team_id),
            )
            cursor.execute(
                """
                INSERT INTO football.team_provider_mappings (
                    team_id, provider_id, provider_team_id, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                ) SELECT %s, id, %s, %s, %s, 'deterministic', 1.0, %s
                FROM football.providers WHERE code = 'api_football'
                """,
                (
                    team_id,
                    provider_team_id,
                    observed_at,
                    observed_at,
                    api_snapshot,
                ),
            )

    fixture = {
        "fixture": {
            "id": 5001,
            "date": "2026-10-10T15:00:00+00:00",
            "status": {"short": "NS"},
            "venue": {"name": "Test Ground"},
        },
        "league": {
            "id": 39,
            "name": "Premier League",
            "country": "England",
            "season": 2026,
            "round": "Regular Season - 1",
        },
        "teams": {
            "home": {"id": 1001, "name": "Canonical Home FC", "logo": None},
            "away": {"id": 1002, "name": "Canonical Away FC", "logo": None},
        },
        "goals": {"home": None, "away": None},
    }
    sync._store_fixture_competition(fixture, competition_id, observed_at)
    season_id = stable_id("season", competition_id, 2026)
    sync._ensure_season(competition_id, season_id)
    fixture_id = stable_id("existing-api-fixture", 5001)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fixture_id, competition_id, season_id),
        )
        sync._ensure_match_mapping(cursor, fixture_id, "5001", api_snapshot, observed_at)
        cursor.execute(
            """
            INSERT INTO football.product_fixtures (
                fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                status, forecast_availability, updated_at
            ) VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', %s)
            """,
            (
                fixture_id,
                competition_id,
                duplicate_home_id,
                duplicate_away_id,
                datetime(2026, 10, 10, 15, tzinfo=UTC),
                observed_at,
            ),
        )

    sync._store_fixtures([fixture], api_snapshot, observed_at)
    created = sync.refresh_forecasts(observed_at)

    assert canonical_home_id != duplicate_home_id
    assert canonical_away_id != duplicate_away_id

    with connection.cursor() as cursor:
        stored_fixture = cursor.execute(
            """
            SELECT home_team_id, away_team_id, forecast_availability
            FROM football.product_fixtures WHERE fixture_id = %s
            """,
            (fixture_id,),
        ).fetchone()
        aliases = cursor.execute(
            """
            SELECT provider_team_id, team_id
            FROM football.product_team_aliases
            WHERE provider_code = 'api_football' AND provider_team_id IN ('1001', '1002')
            ORDER BY provider_team_id
            """
        ).fetchall()
        active_mappings = cursor.execute(
            """
            SELECT mapping.provider_team_id, mapping.team_id
            FROM football.team_provider_mappings mapping
            JOIN football.providers provider ON provider.id = mapping.provider_id
            WHERE provider.code = 'api_football'
              AND mapping.provider_team_id IN ('1001', '1002')
              AND mapping.valid_to IS NULL
            ORDER BY mapping.provider_team_id
            """
        ).fetchall()
        closed_mappings = cursor.execute(
            """
            SELECT mapping.provider_team_id, mapping.team_id, mapping.valid_to
            FROM football.team_provider_mappings mapping
            JOIN football.providers provider ON provider.id = mapping.provider_id
            WHERE provider.code = 'api_football'
              AND mapping.provider_team_id IN ('1001', '1002')
              AND mapping.valid_to IS NOT NULL
            ORDER BY mapping.provider_team_id
            """
        ).fetchall()

    assert created == 0
    assert stored_fixture == (
        duplicate_home_id,
        duplicate_away_id,
        "SOURCE_DATA_INCOMPLETE",
    )
    assert aliases == [("1001", duplicate_home_id), ("1002", duplicate_away_id)]
    assert active_mappings == [("1001", duplicate_home_id), ("1002", duplicate_away_id)]
    assert closed_mappings == []


def test_fixture_sync_preserves_alias_when_historical_identity_is_ambiguous(
    connection: Connection[Any], tmp_path: Path
) -> None:
    observed_at = datetime(2026, 10, 3, 6, tzinfo=UTC)
    sync = ProductSync(
        connection,
        ApiFootballClient("test"),
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )
    snapshot_id = sync._record_response(
        "fixtures-2026-10-10",
        ApiResponse("/fixtures", observed_at, b"{}", (), None),
    )
    competition_id = sync._competition_id("999001", snapshot_id)
    season_id = stable_id("season", competition_id, 2026)
    sync._ensure_season(competition_id, season_id)

    duplicate_id = stable_id("team", "api_football", "2001")
    candidate_ids = (
        stable_id("team", "openfootball", "shared-club-a"),
        stable_id("team", "football_data_uk", "shared-club-b"),
    )
    opponent_id = stable_id("team", "test", "opponent")
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO football.product_competitions (
                competition_id, name, country, continent, division, competition_type,
                season_label, fixtures_available, results_available, standings_available,
                h2h_available, forecast_available, xg_available, team_stats_available,
                availability_status, source_roles, updated_at
            ) VALUES (
                %s, 'Identity Test League', 'England', 'Europe', 1, 'LEAGUE', '2026',
                true, true, false, false, false, false, false,
                'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
            )
            """,
            (competition_id, observed_at),
        )
        for team_id, name in (
            (duplicate_id, "Shared Club"),
            (candidate_ids[0], "Shared Club A"),
            (candidate_ids[1], "Shared Club B"),
            (opponent_id, "Opponent"),
        ):
            cursor.execute(
                "INSERT INTO football.teams (id, entity_kind) VALUES (%s, 'club')",
                (team_id,),
            )
            cursor.execute(
                """
                INSERT INTO football.product_teams (team_id, name, country, updated_at)
                VALUES (%s, %s, 'England', %s)
                """,
                (team_id, name, observed_at),
            )
        cursor.execute(
            """
            INSERT INTO football.product_team_aliases (
                provider_code, provider_team_id, normalized_name, country, team_id
            ) VALUES
                ('api_football', '2001', 'shared club', 'England', %s),
                ('openfootball', 'shared-club-a', 'shared club', 'England', %s),
                ('football_data_uk', 'shared-club-b', 'shared club', 'England', %s)
            """,
            (duplicate_id, candidate_ids[0], candidate_ids[1]),
        )
        for index, candidate_id in enumerate(candidate_ids):
            match_id = stable_id("ambiguous-history", index)
            cursor.execute(
                """
                INSERT INTO football.matches (id, competition_id, season_id)
                VALUES (%s, %s, %s)
                """,
                (match_id, competition_id, season_id),
            )
            cursor.execute(
                """
                INSERT INTO football.product_team_match_history (
                    fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                    home_goals, away_goals, source_provider_code, source_snapshot_id,
                    source_kickoff_precision
                ) VALUES (%s, %s, %s, %s, %s, 1, 0, 'api_football', %s, 'EXACT')
                """,
                (
                    match_id,
                    competition_id,
                    candidate_id,
                    opponent_id,
                    datetime(2026, 9, index + 1, 12, tzinfo=UTC),
                    snapshot_id,
                ),
            )

    resolved = sync._team_id(
        {"id": 2001, "name": "Shared Club", "logo": None},
        "England",
        snapshot_id,
        observed_at,
    )

    with connection.cursor() as cursor:
        alias_team_id = _first(
            cursor.execute(
                """
                SELECT team_id FROM football.product_team_aliases
                WHERE provider_code = 'api_football' AND provider_team_id = '2001'
                """
            ).fetchone()
        )

    assert resolved == duplicate_id
    assert alias_team_id == duplicate_id


def test_fixture_sync_creates_new_season_for_existing_competition(
    connection: Connection[Any], tmp_path: Path
) -> None:
    observed_at = datetime(2026, 10, 3, 6, tzinfo=UTC)
    sync = ProductSync(
        connection,
        ApiFootballClient("test"),
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )
    snapshot_id = sync._record_response(
        "fixtures-2026-10-03",
        ApiResponse("/fixtures", observed_at, b"{}", (), None),
    )
    provider_competition_id = 987654
    competition_id = sync._competition_id(str(provider_competition_id), snapshot_id)
    old_season_id = stable_id("season", competition_id, 2025)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
            (old_season_id, competition_id),
        )
        cursor.execute(
            """
            INSERT INTO football.product_competitions (
                competition_id, name, country, continent, division, competition_type,
                season_label, fixtures_available, results_available, standings_available,
                h2h_available, forecast_available, xg_available, team_stats_available,
                availability_status, source_roles, updated_at
            ) VALUES (
                %s, 'Premier League', 'England', 'Europe', 1, 'LEAGUE', '2025',
                true, true, true, false, false, false, false,
                'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
            )
            """,
            (competition_id, observed_at),
        )

    fixture = {
        "fixture": {
            "id": 1001,
            "date": "2026-10-03T15:00:00+00:00",
            "status": {"short": "NS"},
            "venue": {"name": "Test Ground"},
        },
        "league": {
            "id": provider_competition_id,
            "name": "Premier League",
            "country": "England",
            "season": 2026,
            "round": "Regular Season - 1",
        },
        "teams": {
            "home": {"id": 1, "name": "Home FC", "logo": None},
            "away": {"id": 2, "name": "Away FC", "logo": None},
        },
        "goals": {"home": None, "away": None},
    }
    fixtures = sync._store_fixtures([fixture], snapshot_id, observed_at)
    corrected_fixture = {
        **fixture,
        "fixture": {
            **fixture["fixture"],
            "date": "2026-10-03T16:00:00+00:00",
            "status": {"short": "FT"},
        },
        "goals": {"home": 2, "away": 1},
    }
    # A correction arrives in a later response, which is its own snapshot.
    corrected_at = observed_at + timedelta(hours=1)
    corrected_snapshot = sync._record_response(
        "fixtures-2026-10-03",
        ApiResponse("/fixtures", corrected_at, b'{"corrected":true}', (), None),
    )
    sync._store_fixtures([corrected_fixture], corrected_snapshot, corrected_at)

    new_season_id = stable_id("season", competition_id, 2026)
    with connection.cursor() as cursor:
        stored_season = cursor.execute(
            "SELECT competition_id FROM football.seasons WHERE id = %s",
            (new_season_id,),
        ).fetchone()
        stored_fixtures = cursor.execute(
            """
            SELECT kickoff_at, status, home_score, away_score
            FROM football.product_fixtures
            WHERE competition_id = %s
            """,
            (competition_id,),
        ).fetchall()

    assert len(fixtures) == 1
    assert stored_season == (competition_id,)
    assert stored_fixtures == [(datetime(2026, 10, 3, 16, tzinfo=UTC), "FINISHED", 2, 1)]


def test_fixture_sync_accepts_successful_empty_provider_response(
    connection: Connection[Any], tmp_path: Path
) -> None:
    client = ApiFootballClient(
        "test",
        transport=lambda _url, _headers: b'{"errors":{},"response":[]}',
    )
    sync = ProductSync(
        connection,
        client,
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )

    fixture_count, league_seasons = sync._store_requested_fixtures(date(2026, 10, 3))

    assert fixture_count == 0
    assert league_seasons == []


def test_fixture_backfill_uses_provider_neutral_historical_result(
    connection: Connection[Any], tmp_path: Path
) -> None:
    observed_at = datetime(2026, 10, 3, 6, tzinfo=UTC)
    store = HistoricalBackfillStore(
        connection, "football_data_uk", "Football-Data.co.uk", "test-v1"
    )
    snapshot_id = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/result.csv",
        source_revision="c" * 64,
        acquired_at=observed_at,
        manifest_path="test/result.csv",
        payload=(
            b"Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
            b"E0,30/09/2026,20:45,Result Home,Result Away,2,1\n"
        ),
    )
    result = HistoricalMatch(
        provider_match_id="test-result-1",
        provider_competition_id="E0",
        competition_name="Premier League",
        country="England",
        division=1,
        season="2026-2027",
        home_team_id="Result Home",
        home_team_name="Result Home",
        away_team_id="Result Away",
        away_team_name="Result Away",
        kickoff_at=datetime(2026, 9, 30, 19, 45, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=2,
        away_goals=1,
        source_path="test/result.csv",
    )
    assert store.import_match(result, snapshot_id, observed_at) == "inserted"
    admit_provider_mappings(connection, tmp_path, "football_data_uk")
    with connection.cursor() as cursor:
        history = cursor.execute(
            """
            SELECT history.competition_id, history.home_team_id, history.away_team_id,
                   history.kickoff_at, m.season_id
            FROM football.product_team_match_history history
            JOIN football.matches m ON m.id = history.fixture_id
            WHERE history.source_snapshot_id = %s
            """,
            (snapshot_id,),
        ).fetchone()
    assert history is not None
    competition_id, home_id, away_id, kickoff_at, season_id = history
    fixture_id = stable_id("scheduled-before-result", competition_id, home_id, away_id)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fixture_id, competition_id, season_id),
        )
        cursor.execute(
            """
            INSERT INTO football.product_fixtures (
                fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                status, forecast_availability, updated_at
            ) VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', %s)
            """,
            (fixture_id, competition_id, home_id, away_id, kickoff_at, observed_at),
        )
    sync = ProductSync(
        connection,
        ApiFootballClient("test"),
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )

    changed = sync.backfill_fixtures_from_history(date(2026, 9, 29), date(2026, 10, 1), observed_at)

    with connection.cursor() as cursor:
        stored = cursor.execute(
            """
            SELECT status, home_score, away_score
            FROM football.product_fixtures WHERE fixture_id = %s
            """,
            (fixture_id,),
        ).fetchone()
        logical_count = _first(
            cursor.execute(
                """
                SELECT count(*) FROM football.product_fixtures
                WHERE competition_id = %s AND home_team_id = %s AND away_team_id = %s
                  AND kickoff_at::date = %s
                """,
                (competition_id, home_id, away_id, kickoff_at.date()),
            ).fetchone()
        )
    assert changed == 1
    assert stored == ("FINISHED", 2, 1)
    assert logical_count == 1

    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE football.product_fixtures
            SET home_score = 4, away_score = 4
            WHERE fixture_id = %s
            """,
            (fixture_id,),
        )
    assert (
        sync.backfill_fixtures_from_history(date(2026, 9, 29), date(2026, 10, 1), observed_at) == 0
    )
    with connection.cursor() as cursor:
        preserved = cursor.execute(
            """
            SELECT status, home_score, away_score
            FROM football.product_fixtures WHERE fixture_id = %s
            """,
            (fixture_id,),
        ).fetchone()
    assert preserved == ("FINISHED", 4, 4)


def test_standings_refresh_handles_teams_swapping_positions(
    connection: Connection[Any], tmp_path: Path
) -> None:
    observed_at = datetime(2026, 10, 3, 6, tzinfo=UTC)
    sync = ProductSync(
        connection,
        ApiFootballClient("test"),
        tmp_path,
        PROJECT_ROOT / MODEL_ARTIFACT_PATH,
    )
    snapshot_id = sync._record_response(
        "standings-39-2026",
        ApiResponse("/standings", observed_at, b"{}", (), None),
    )
    competition_id = sync._competition_id("39", snapshot_id)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO football.product_competitions (
                competition_id, name, country, continent, competition_type,
                season_label, fixtures_available, results_available, standings_available,
                h2h_available, forecast_available, xg_available, team_stats_available,
                availability_status, source_roles, updated_at
            ) VALUES (
                %s, 'Premier League', 'England', 'Europe', 'LEAGUE', '2026',
                true, true, true, false, false, false, false,
                'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
            )
            """,
            (competition_id, observed_at),
        )
    first_team = sync._team_id(
        {"id": 1, "name": "First FC", "logo": None},
        "England",
        snapshot_id,
        observed_at,
    )
    second_team = sync._team_id(
        {"id": 2, "name": "Second FC", "logo": None},
        "England",
        snapshot_id,
        observed_at,
    )
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO football.product_standings (
                competition_id, team_id, position, played, won, drawn, lost,
                goals_for, goals_against, goal_difference, points,
                source_provider_code, updated_at
            ) VALUES (%s, %s, %s, 1, 1, 0, 0, 1, 0, 1, 3, 'api_football', %s)
            """,
            (
                (competition_id, first_team, 1, observed_at),
                (competition_id, second_team, 2, observed_at),
            ),
        )
    rows = (
        {
            "league": {
                "id": 39,
                "country": "England",
                "standings": [
                    [
                        {
                            "rank": 1,
                            "team": {"id": 2, "name": "Second FC", "logo": None},
                            "all": {
                                "played": 2,
                                "win": 2,
                                "draw": 0,
                                "lose": 0,
                                "goals": {"for": 3, "against": 0},
                            },
                            "goalsDiff": 3,
                            "points": 6,
                        },
                        {
                            "rank": 2,
                            "team": {"id": 1, "name": "First FC", "logo": None},
                            "all": {
                                "played": 2,
                                "win": 1,
                                "draw": 0,
                                "lose": 1,
                                "goals": {"for": 1, "against": 1},
                            },
                            "goalsDiff": 0,
                            "points": 3,
                        },
                    ]
                ],
            }
        },
    )

    assert sync._store_standings(rows, snapshot_id, observed_at) == 2
    with connection.cursor() as cursor:
        positions = cursor.execute(
            """
            SELECT team_id, position FROM football.product_standings
            WHERE competition_id = %s ORDER BY position
            """,
            (competition_id,),
        ).fetchall()
    assert positions == [(second_team, 1), (first_team, 2)]


def _store(connection: Connection[Any], root: Path, parser: str) -> HistoricalBackfillStore:
    return HistoricalBackfillStore(
        connection, "openfootball", "OpenFootball", parser, data_root=root
    )


def test_newer_parser_reads_imported_resources_again(
    tmp_path: Path, connection: Connection[Any]
) -> None:
    """Root cause: UEFA kickoffs were never re-parsed after the parser changed."""
    acquired = datetime(2026, 12, 5, tzinfo=UTC)
    path = "2025-26/uefa.cl.json"
    payload = b'{"matches":[]}\n'
    digest = hashlib.sha256(payload).hexdigest()
    old, new = _store(connection, tmp_path, "of-v1"), _store(connection, tmp_path, "of-v2")
    snapshot = _test_snapshot(
        old,
        tmp_path,
        source_identity="test/reparse",
        source_revision="a" * 40,
        acquired_at=acquired,
        manifest_path=path,
        payload=payload,
    )
    # Legacy import (no progress row) counts for its own parser only.
    assert old.resource_already_imported(path, digest)
    assert not new.resource_already_imported(path, digest)
    assert not new.resource_path_already_imported(path)

    def progress() -> tuple[Any, ...] | None:
        return connection.execute(
            """SELECT progress.parser_version, progress.completed_at IS NOT NULL
                 FROM football.product_history_resource_imports progress
                 JOIN football.source_resources resource
                   ON resource.id = progress.source_resource_id
                WHERE resource.source_snapshot_id = %s""",
            (snapshot,),
        ).fetchone()

    def register(store: HistoricalBackfillStore) -> UUID:
        return store.record_resource(
            snapshot_id=snapshot,
            provider_path=path,
            payload=payload,
            media_type="application/json",
            acquired_at=acquired,
            import_pending=True,
        )

    resource = register(new)
    assert progress() == ("of-v2", False)
    assert not new.resource_already_imported(path, digest)
    register(new)  # An unfinished import by the same parser resumes.
    new.complete_resource_import(resource)
    assert progress() == ("of-v2", True)
    assert new.resource_already_imported(path, digest)
    assert new.resource_path_already_imported(path)
    assert not old.resource_already_imported(path, digest)
    register(new)  # Finished by this parser: nothing restarts.
    assert progress() == ("of-v2", True)


def test_kickoff_read_again_is_held_for_review_not_reported_as_reused_id(
    tmp_path: Path, connection: Connection[Any]
) -> None:
    observed = datetime(2026, 12, 5, tzinfo=UTC)
    old, new = _store(connection, tmp_path, "of-v1"), _store(connection, tmp_path, "of-v2")
    snapshot = _test_snapshot(
        old,
        tmp_path,
        source_identity="test/kickoff-revision",
        source_revision="b" * 40,
        acquired_at=observed,
        manifest_path="2025-26/uefa.el.json",
    )
    stored = HistoricalMatch(
        provider_match_id="2025-26/uefa.el.json#1",
        provider_competition_id="uefa.el",
        competition_name="Revision League",
        country="World",
        division=None,
        season="2025-26",
        home_team_id="Revision Home",
        home_team_name="Revision Home",
        away_team_id="Revision Away",
        away_team_name="Revision Away",
        kickoff_at=datetime(2025, 10, 2, 21, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=2,
        away_goals=2,
        source_path="2025-26/uefa.el.json",
    )
    assert old.import_match(stored, snapshot, observed) == "inserted"
    revised = replace(stored, kickoff_at=datetime(2025, 10, 2, 19, tzinfo=UTC))
    assert new.import_match(revised, snapshot, observed) == "kickoff_revision"
    # A date-only reading of the same day does not contradict the stored time.
    undated = replace(
        stored,
        kickoff_at=date_only_timestamp(stored.kickoff_at),
        kickoff_precision="DATE_ONLY",
    )
    assert new.import_match(undated, snapshot, observed) == "existing"
    reused = replace(stored, away_team_id="Other Away", away_team_name="Other Away")
    assert new.import_match(reused, snapshot, observed) == "identity_conflict"

    assert connection.execute(
        "SELECT kickoff_at FROM football.product_team_match_history WHERE source_snapshot_id=%s",
        (snapshot,),
    ).fetchall() == [(stored.kickoff_at,)]
    conflicts = connection.execute(
        """SELECT conflict_reason, incoming_facts FROM football.fixture_identity_ingestion_conflicts
            WHERE source_snapshot_id=%s ORDER BY conflict_reason""",
        (snapshot,),
    ).fetchall()
    assert [reason for reason, _ in conflicts] == ["KICKOFF_REVISED", "PROVIDER_MATCH_ID_REUSED"]
    facts = conflicts[0][1]
    assert datetime.fromisoformat(facts["kickoff_at"]) == revised.kickoff_at
    assert datetime.fromisoformat(facts["stored_kickoff_at"]) == stored.kickoff_at
    assert facts["parser_version"] == "of-v2"
    assert "stored_kickoff_at" not in conflicts[1][1]


def test_stable_id_takes_over_the_position_mapping_of_the_same_match(
    tmp_path: Path, connection: Connection[Any]
) -> None:
    """Root cause: position-based OpenFootball match IDs."""
    observed = datetime(2026, 12, 5, tzinfo=UTC)
    store = _store(connection, tmp_path, "of-v4")
    snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/stable-ids",
        source_revision="c" * 40,
        acquired_at=observed,
        manifest_path="2025-26/st.1.json",
    )
    legacy = HistoricalMatch(
        provider_match_id="2025-26/st.1.json#1",
        provider_competition_id="st.1",
        competition_name="Stable League",
        country="World",
        division=1,
        season="2025-26",
        home_team_id="Stable Home",
        home_team_name="Stable Home",
        away_team_id="Stable Away",
        away_team_name="Stable Away",
        kickoff_at=datetime(2025, 9, 6, 14, tzinfo=UTC),
        kickoff_precision="EXACT",
        home_goals=1,
        away_goals=1,
        source_path="2025-26/st.1.json",
    )
    other = replace(
        legacy,
        provider_match_id="2025-26/st.1.json#2",
        away_team_id="Stable Third",
        away_team_name="Stable Third",
        kickoff_at=datetime(2025, 9, 13, 14, tzinfo=UTC),
    )
    assert store.import_match(legacy, snapshot, observed) == "inserted"
    assert store.import_match(other, snapshot, observed) == "inserted"

    def current(native: str) -> list[tuple[Any, ...]]:
        return connection.execute(
            """SELECT m.match_id FROM football.match_provider_mappings m
                 JOIN football.providers p ON p.id = m.provider_id
                WHERE p.code = 'openfootball' AND m.provider_match_id = %s
                  AND m.valid_to IS NULL""",
            (native,),
        ).fetchall()

    fixture = current(legacy.provider_match_id)
    other_fixture = current(other.provider_match_id)
    # Upstream inserted an entry: old position #1 now holds the other match. Its
    # mapping belongs to a different pairing and is not taken over.
    shifted = replace(
        other,
        provider_match_id="2025-26/st.1.json#Stable Home|Stable Third|1",
        previous_provider_match_ids=("2025-26/st.1.json#1",),
    )
    assert store.import_match(shifted, snapshot, observed) == "existing"
    assert current(shifted.provider_match_id) == other_fixture
    assert current(legacy.provider_match_id) == fixture
    # The same match under its stable ID, read with another kickoff: the mapping moves
    # and the kickoff is held for review.
    stable = replace(
        legacy,
        provider_match_id="2025-26/st.1.json#Stable Home|Stable Away|1",
        previous_provider_match_ids=("2025-26/st.1.json#1",),
        kickoff_at=datetime(2025, 9, 6, 13, tzinfo=UTC),
    )
    assert store.import_match(stable, snapshot, observed) == "kickoff_revision"
    assert current(stable.provider_match_id) == fixture
    assert current(legacy.provider_match_id) == []
    assert store.import_match(stable, snapshot, observed) == "kickoff_revision"
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE source_snapshot_id=%s",
        (snapshot,),
    ).fetchone() == (2,)
