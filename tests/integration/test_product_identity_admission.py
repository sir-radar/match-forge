import hashlib
import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.product.api_football import ApiFootballClient, ApiResponse
from football.product.crosswalk_resolution import MappingRecord, _revise_mapping
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_backfill import HistoricalBackfillStore
from football.product.historical_manifest import publish_manifest
from football.product.history_coverage import history_coverage
from football.product.identity_admission import admit_provider_mappings, verify_source_identifier
from football.product.identity_audit import audit_report
from football.product.identity_trust import origin_id
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts, _fotmob_season_rows
from football.product.sync import ProductSync
from football.providers.fotmob import FotmobResponse
from football.providers.pitchapi import (
    PitchApiFixture,
    PitchApiResponse,
    normalize_pitchapi_matches,
)
from psycopg import Connection

from tests.integration.legacy_rows import legacy_path_digest
from tests.integration.test_product_historical_backfill import DATABASE_URL


@pytest.mark.parametrize(
    "provider",
    [
        "api_football",
        "football_data_org",
        "football_data_uk",
        "fotmob",
        "openfootball",
        "pitchapi",
        "statsbomb_open_data",
        "future_provider",
    ],
)
def test_unmatched_history_reports_every_provider_and_counts_native_matches(
    tmp_path: Path, provider: str
) -> None:
    from tests.integration.historical_source_fixture import test_snapshot

    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        now = _cutoff(c)
        store = HistoricalBackfillStore(c, provider, provider, "test-v1", data_root=tmp_path)
        snapshot = test_snapshot(
            store,
            tmp_path,
            source_identity="unmatched-history-test",
            source_revision="test",
            acquired_at=now,
            manifest_path="raw/unmatched.json",
        )
        observation = PitchApiFixture(
            provider_match_id="unmatched-report-test",
            provider_competition_id="native-league",
            provider_home_team_id="native-home",
            provider_away_team_id="native-away",
            home_team_name="Unmatched home",
            away_team_name="Unmatched away",
            kickoff_at=now - timedelta(days=1),
            status="FINISHED",
            provider_status="FT",
            home_score=2,
            away_score=1,
            minute=90,
            added_time=None,
            period=None,
            source_updated_at=None,
            observed_at=now,
            provider_competition_name="Unmatched league",
            result_score_basis="REGULATION_90",
        )
        sync = OperationalProviderSync(c, tmp_path, provider_code=provider)
        sync._store_observation(observation, snapshot, None)
        sync._store_observation(replace(observation, minute=91), snapshot, None)

        report = history_coverage(c, _cutoff(c))

        rows = [
            row
            for row in report["provider_unmatched"]
            if row["provider_code"] == provider
            and row["provider_match_id"] == observation.provider_match_id
        ]
        assert len(rows) == 2
        assert {row["source_snapshot_id"] for row in rows} == {str(snapshot)}
        assert report["provider_unmatched_matches"][provider] >= 1
        distinct_matches = {
            row["provider_match_id"]
            for row in report["provider_unmatched"]
            if row["provider_code"] == provider
        }
        assert report["provider_unmatched_matches"][provider] == len(distinct_matches)
        assert report["pitchapi_unmatched"] == [
            row for row in report["provider_unmatched"] if row["provider_code"] == "pitchapi"
        ]
        assert c.execute(
            "SELECT canonical_fixture_id FROM football.product_provider_fixture_observations "
            "WHERE source_snapshot_id=%s",
            (snapshot,),
        ).fetchall() == [(None,), (None,)]


def test_scottish_archive_proves_country_scoped_ids_without_changing_source(tmp_path: Path) -> None:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        for code in ("SC1", "SC2", "SC3"):
            bundle.writestr(
                f"{code}.csv",
                f"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n{code},05/08/2000,Home,Away,1,0\n",
            )
    raw = archive.getvalue()
    acquired = datetime(2026, 9, 1, tzinfo=UTC)
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        manifest = publish_manifest(
            tmp_path,
            provider="football_data_uk",
            source_identity="test/scotland.zip",
            source_revision="test",
            acquired_at=acquired,
            resources=[("test/scotland.zip", "raw/scotland.zip", raw)],
        )
        store = HistoricalBackfillStore(
            connection, "football_data_uk", "Football Data", "test-v1", data_root=tmp_path
        )
        snapshot = store.ensure_snapshot(
            source_identity="test/scotland.zip",
            source_revision="test",
            acquired_at=acquired,
            manifest_path=manifest,
        )
        store.record_resource(
            snapshot_id=snapshot,
            provider_path="test/scotland.zip",
            payload=raw,
            media_type="application/zip",
            acquired_at=acquired,
        )
        before = connection.execute(
            "SELECT to_jsonb(r) FROM football.source_resources r WHERE source_snapshot_id=%s",
            (snapshot,),
        ).fetchall()
        for code in ("SC1", "SC2", "SC3"):
            proof = verify_source_identifier(
                connection, tmp_path, snapshot, "football_data_uk", "competition", code, "Scotland"
            )
            assert proof is not None
            assert proof["sha256"] == hashlib.sha256(raw).hexdigest()
            assert proof["acquired_at"] == acquired.isoformat()
            assert (
                verify_source_identifier(
                    connection,
                    tmp_path,
                    snapshot,
                    "football_data_uk",
                    "competition",
                    code,
                    "England",
                )
                is None
            )
        assert (
            connection.execute(
                "SELECT to_jsonb(r) FROM football.source_resources r WHERE source_snapshot_id=%s",
                (snapshot,),
            ).fetchall()
            == before
        )
        (tmp_path / "raw/scotland.zip").write_bytes(raw + b"tampered")
        assert (
            verify_source_identifier(
                connection, tmp_path, snapshot, "football_data_uk", "competition", "SC1", "Scotland"
            )
            is None
        )


@pytest.mark.parametrize(
    ("native_competition", "league", "country", "club_country", "clock"),
    [
        ("en.1", 39, "England", "Wales", "20:00"),
        ("uefa.cl", 2, "World", "Italy", "21:00"),
    ],
)
def test_manual_openfootball_review_verifies_source_country_namespace(
    tmp_path: Path,
    native_competition: str,
    league: int,
    country: str,
    club_country: str,
    clock: str,
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        acquired = _cutoff(c)
        fixture = {
            "fixture": {
                "id": 1880010001,
                "date": "2024-09-17T19:00:00+00:00",
                "status": {"short": "FT"},
                "venue": {},
            },
            "league": {"id": league, "name": "Namespace cup", "country": country, "season": 2024},
            "teams": {
                "home": {"id": 1880010002, "name": "Namespace home"},
                "away": {"id": 1880010003, "name": "Namespace away"},
            },
            "goals": {"home": 2, "away": 1},
        }
        raw = json.dumps({"response": [fixture]}).encode()
        target_sync = ProductSync(
            c, ApiFootballClient("retained-only"), tmp_path, tmp_path / "unused"
        )
        target_snapshot = target_sync._record_response(
            "test-namespace-target", ApiResponse("/fixtures", acquired, raw, (fixture,), None)
        )
        target_sync._store_history([fixture], target_snapshot, acquired)
        target, home, away = c.execute(
            "SELECT fixture_id,home_team_id,away_team_id "
            "FROM football.product_team_match_history WHERE source_snapshot_id=%s",
            (target_snapshot,),
        ).fetchone()
        c.execute(
            "UPDATE football.product_teams SET country=%s WHERE team_id=ANY(%s::uuid[])",
            (club_country, [home, away]),
        )
        admit_provider_mappings(c, tmp_path, "api_football", target_snapshot)
        source_path = f"2024-25/{native_competition}.json"
        payload = {
            "matches": [
                {
                    "date": "2024-09-17",
                    "time": clock,
                    "team1": "Namespace home",
                    "team2": "Namespace away",
                    "score": {"ft": [2, 1]},
                }
            ]
        }
        source_raw = json.dumps(payload).encode()
        manifest = publish_manifest(
            tmp_path,
            provider="openfootball",
            source_identity="test-namespace-source",
            source_revision="d" * 40,
            acquired_at=acquired,
            resources=[(source_path, "raw/namespace.json", source_raw)],
        )
        store = HistoricalBackfillStore(
            c, "openfootball", "OpenFootball", "test-v2", data_root=tmp_path
        )
        snapshot = store.ensure_snapshot(
            source_identity="test-namespace-source",
            source_revision="d" * 40,
            acquired_at=acquired,
            manifest_path=manifest,
        )
        store.record_resource(
            snapshot_id=snapshot,
            provider_path=source_path,
            payload=source_raw,
            media_type="application/json",
            acquired_at=acquired,
        )
        row = PitchApiFixture(
            provider_match_id=source_path + "#1",
            provider_competition_id=native_competition,
            provider_home_team_id="Namespace home",
            provider_away_team_id="Namespace away",
            home_team_name="Namespace home",
            away_team_name="Namespace away",
            kickoff_at=datetime(2024, 9, 17, 19, tzinfo=UTC),
            status="FINISHED",
            provider_status="FT",
            home_score=2,
            away_score=1,
            minute=None,
            added_time=None,
            period=None,
            source_updated_at=None,
            observed_at=acquired,
            provider_competition_name="Namespace cup",
            result_score_basis="REGULATION_90",
        )
        sync = OperationalProviderSync(c, tmp_path, provider_code="openfootball")
        sync._store_observation(row, snapshot, None)
        before = _cutoff(c)
        sync.apply_reviewed_mapping(row.provider_match_id, target, source_snapshot_id=snapshot)

        decisions = c.execute(
            "SELECT disposition,evidence->>'country' FROM football.product_identity_admissions "
            "WHERE provider_code='openfootball' AND entity_type='team' AND source_snapshot_id=%s",
            (snapshot,),
        ).fetchall()
        assert decisions == [("CROSSWALK", country)] * 2
        assert c.execute(
            "SELECT DISTINCT country FROM football.product_teams WHERE team_id=ANY(%s::uuid[])",
            ([home, away],),
        ).fetchall() == [(club_country,)]
        assert c.execute(
            "SELECT count(*) FROM football.product_identity_admissions "
            "WHERE provider_code='openfootball' AND source_snapshot_id=%s AND decided_at<=%s",
            (snapshot, before),
        ).fetchone() == (0,)
        (tmp_path / "raw/namespace.json").write_bytes(source_raw + b" ")
        rejected = admit_provider_mappings(c, tmp_path, "openfootball", snapshot)
        assert rejected and all(d["disposition"] == "UNRESOLVED" for d in rejected)


@pytest.mark.parametrize(
    ("native_id", "target_provider", "target_identifier", "country", "allowed", "column"),
    [
        ("37", "football_data_uk", "Huddersfield", "England", True, "origin_country"),
        ("1374", "openfootball", "Mansfield Town", "England", True, "origin_country"),
        ("37", "football_data_uk", "Huddersfield", "Scotland", False, "origin_country"),
        ("1880030888", "football_data_uk", "Huddersfield", "England", False, "origin_country"),
        # A corrected displayed country leaves the origin, and so the anchor, unchanged.
        ("37", "football_data_uk", "Huddersfield", "Scotland", True, "country"),
    ],
)
def test_native_archive_crosswalk_preview_requires_origin_country_and_original_bytes(
    tmp_path, native_id, target_provider, target_identifier, country, allowed, column
):
    from football.product.resolution_actions import preview

    from tests.integration.historical_source_fixture import test_snapshot

    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        acquired = _cutoff(c)
        target = origin_id("team", target_provider, target_identifier, "England")
        target_store = HistoricalBackfillStore(
            c, target_provider, "Synthetic archive", "test-crosswalk", data_root=tmp_path
        )
        if target_provider == "football_data_uk":
            raw = (
                "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"
                f"E2,01/09/2026,{target_identifier},Synthetic Opponent,2,1\n"
            ).encode()
            path = "crosswalk/E2.csv"
        else:
            raw = json.dumps(
                {"matches": [{"team1": target_identifier, "team2": "Synthetic Opponent"}]}
            ).encode()
            path = "crosswalk/en.3.json"
        target_snapshot = test_snapshot(
            target_store,
            tmp_path,
            source_identity="synthetic-archive",
            source_revision="test",
            acquired_at=acquired,
            manifest_path=path,
            payload=raw,
        )
        c.execute("INSERT INTO football.teams(id) VALUES(%s)", (target,))
        c.execute(
            "INSERT INTO football.product_teams(team_id,name,country,updated_at) "
            "VALUES(%s,%s,'England',%s)",
            (target, target_identifier, acquired),
        )
        c.execute(
            """INSERT INTO football.team_provider_mappings
            (team_id,provider_id,provider_team_id,first_seen_at,last_seen_at,
             mapping_method,mapping_confidence,source_snapshot_id)
            VALUES(%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (
                target,
                target_store._provider_id(),
                target_identifier,
                acquired,
                acquired,
                target_snapshot,
            ),
        )
        decisions = admit_provider_mappings(c, tmp_path, target_provider, target_snapshot)
        assert [(d["provider_id"], d["disposition"]) for d in decisions] == [
            (target_identifier, "ORIGIN_ANCHOR")
        ]
        native_store = HistoricalBackfillStore(
            c, "api_football", "Synthetic native", "test-crosswalk", data_root=tmp_path
        )
        native_raw = json.dumps(
            {
                "response": [
                    {
                        "fixture": {"id": 1880030001, "date": "2026-09-01T18:00:00+00:00"},
                        "league": {"id": 41, "country": "England", "season": 2026},
                        "teams": {
                            "home": {"id": int(native_id), "name": target_identifier},
                            "away": {"id": 1880030999, "name": "Synthetic Opponent"},
                        },
                    }
                ]
            }
        ).encode()
        source = test_snapshot(
            native_store,
            tmp_path,
            source_identity="synthetic-native",
            source_revision="test",
            acquired_at=acquired,
            manifest_path="crosswalk/native.json",
            payload=native_raw,
        )
        key = c.execute(
            """INSERT INTO football.team_provider_mappings
            (team_id,provider_id,provider_team_id,first_seen_at,last_seen_at,
             mapping_method,mapping_confidence,source_snapshot_id)
            VALUES(%s,%s,%s,%s,%s,'explicit_crosswalk',1,%s) RETURNING id""",
            (target, native_store._provider_id(), native_id, acquired, acquired, source),
        ).fetchone()[0]
        c.execute(
            f"UPDATE football.product_teams SET {column}=%s WHERE team_id=%s", (country, target)
        )
        request = {
            "case_key": f"team:{key}",
            "action": "APPROVE",
            "reason": "Synthetic native/archive qualification",
            "candidate": {},
        }
        assert preview(c, tmp_path, request)["allowed"] is allowed
        (tmp_path / "crosswalk/native.json").write_bytes(native_raw + b"tampered")
        assert preview(c, tmp_path, request)["allowed"] is False


def _history(connection: Connection[Any], root: Path, *, exact: bool = False) -> None:
    acquired_at = datetime(2026, 9, 1, tzinfo=UTC)
    raw = b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\nE0,01/08/2026,Home,Away,2,1\n"
    if exact:
        raw = b"Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\nE0,01/08/2026,15:00,Home,Away,2,1\n"
    manifest = publish_manifest(
        root,
        provider="football_data_uk",
        source_identity="test/season.csv",
        source_revision="test",
        acquired_at=acquired_at,
        resources=[("test/season.csv", "raw/season.csv", raw)],
    )
    store = HistoricalBackfillStore(
        connection, "football_data_uk", "Football Data", "test-v1", data_root=root
    )
    snapshot = store.ensure_snapshot(
        source_identity="test/season.csv",
        source_revision="test",
        acquired_at=acquired_at,
        manifest_path=manifest,
    )
    store.record_resource(
        snapshot_id=snapshot,
        provider_path="test/season.csv",
        payload=raw,
        media_type="text/csv",
        acquired_at=acquired_at,
    )
    match = parse_csv_resource(
        raw, source_path="test/season.csv", season="2026", country_hint="England"
    )[0]
    assert store.import_match(match, snapshot, acquired_at) == "inserted"


def _cutoff(connection: Connection[Any]) -> datetime:
    row = connection.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def _eligible(connection: Connection[Any], cutoff: datetime) -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT fixture_id, home_goals, away_goals FROM football.product_eligible_history_at(%s)",
        (cutoff,),
    ).fetchall()


def _review_pair(connection: Connection[Any], root: Path) -> tuple[Any, ...]:
    _history(connection, root, exact=True)
    admit_provider_mappings(connection, root, "football_data_uk")
    fixture, kickoff = connection.execute(
        "SELECT fixture_id,kickoff_at FROM football.product_team_match_history"
    ).fetchone()
    sync = OperationalProviderSync(connection, root, provider_code="fotmob")
    # Retained source time must precede both database and verifier clocks.
    observed_at = datetime(2026, 9, 1, tzinfo=UTC)
    sync._materialize_history_fixture(fixture, observed_at)
    payload = {
        "details": {
            "id": 47,
            "name": "English Premier League",
            "selectedSeason": "2026/2027",
            "country": "ENG",
        },
        "fixtures": {
            "allMatches": [
                {
                    "id": "47001",
                    "home": {"id": "471", "name": "Home"},
                    "away": {"id": "472", "name": "Away"},
                    "status": {
                        "utcTime": kickoff.isoformat(),
                        "finished": True,
                        "started": True,
                        "cancelled": False,
                        "scoreStr": "2 - 1",
                        "reason": {"short": "FT"},
                    },
                }
            ]
        },
    }
    raw = json.dumps(payload).encode()
    response = FotmobResponse("league", observed_at, hashlib.sha256(raw).hexdigest(), raw, payload)
    snapshot = sync._record_response("league-47-2026/2027", response)
    row = _fotmob_season_rows(response, "47", "2026/2027")[0]
    sync._store_observation(row, snapshot, None)
    return sync, fixture, snapshot, row


def test_serving_review_fixture_is_independent_of_host_clock_skew(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host_datetime = datetime

    class AheadClock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return host_datetime.now(tz) + timedelta(days=1)

    monkeypatch.setitem(globals(), "datetime", AheadClock)
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(connection, tmp_path)
        assert row.observed_at <= _cutoff(connection)
        member = sync._create_provider_scoped_fixture(row, snapshot, season_label="2026/2027")
        assert member is not None and member != fixture


def _active_duplicates(connection: Connection[Any]) -> set[tuple[Any, Any]]:
    return set(
        connection.execute(
            """SELECT member_fixture_id,representative_fixture_id
               FROM football.fixture_identity_resolutions
               WHERE active AND resolution_status='DUPLICATE_RESOLVED'"""
        ).fetchall()
    )


@pytest.mark.parametrize("target_final", [True, False])
def test_review_never_resolves_two_copies_into_each_other(
    tmp_path: Path, target_final: bool
) -> None:
    """A reviewed target already resolved into the original takes over as representative,
    unless only the original is final; the two never name each other (which hides both)."""
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        original = sync._create_provider_scoped_fixture(row, snapshot, season_label="2026/2027")
        assert original is not None and original != fixture
        target = c.execute(
            """SELECT fixture_id,competition_id,home_team_id,away_team_id
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (fixture,),
        ).fetchone()
        if not target_final:
            c.execute(
                """UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,
                   away_score=NULL WHERE fixture_id=%s""",
                (fixture,),
            )
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                 canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                 resolution_status,resolution_reason,evidence_json,evidence_sha256,
                 resolution_version,active,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','same event','{}'::jsonb,%s,
                       'test-same-event',true,clock_timestamp())""",
            (original, fixture, original, "c" * 64),
        )
        sync._resolve_reviewed_member(original, target, row, snapshot, uuid4())
        expected = {(original, fixture)} if target_final else {(fixture, original)}
        assert _active_duplicates(c) == expected
        # The database refuses the reverse write whichever writer attempts it.
        member, representative = next(iter(expected))
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                 canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                 resolution_status,resolution_reason,evidence_json,evidence_sha256,
                 resolution_version,active,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','reverse','{}'::jsonb,%s,
                       'test-reverse',true,clock_timestamp())""",
            (member, representative, member, "d" * 64),
        )
        assert _active_duplicates(c) == expected


def test_review_fixture_is_verifiable_when_database_clock_is_ahead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        knowledge_time = _cutoff(connection) - timedelta(seconds=1)

        class VerifierClock(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return knowledge_time.astimezone(tz)

        monkeypatch.setattr("football.product.identity_admission.datetime", VerifierClock)
        sync, fixture, snapshot, row = _review_pair(connection, tmp_path)
        assert row.observed_at <= knowledge_time
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)


def test_competition_review_does_not_admit_teams_or_complete_the_source_season(
    tmp_path: Path,
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        before = _cutoff(c)
        sync.apply_reviewed_mapping(
            row.provider_match_id, fixture, source_snapshot_id=snapshot, competition_only=True
        )
        assert c.execute(
            "SELECT count(*) FROM football.team_provider_mappings m "
            "JOIN football.providers p ON p.id=m.provider_id WHERE p.code='fotmob'"
        ).fetchone() == (0,)
        assert (
            sync._season_qualification(snapshot, [row], SyncCounts(matched=1))["status"]
            == "BLOCKED_IDENTITY"
        )
        assert len(_eligible(c, before)) == 1
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        assert (
            sync._season_qualification(snapshot, [row], SyncCounts(matched=1))["status"]
            == "COMPLETED"
        )
        events = c.execute("SELECT count(*) FROM football.product_identity_admissions").fetchone()
        reviews = c.execute(
            "SELECT count(*) FROM football.product_provider_mapping_decisions"
        ).fetchone()
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        assert (
            c.execute("SELECT count(*) FROM football.product_identity_admissions").fetchone()
            == events
        )
        assert (
            c.execute("SELECT count(*) FROM football.product_provider_mapping_decisions").fetchone()
            == reviews
        )
        assert len(_eligible(c, before)) == 1


def test_qualified_source_replaces_only_unqualified_equal_score_history(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        old_source = c.execute(
            "SELECT source_snapshot_id FROM football.product_team_match_history"
        ).fetchone()[0]
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        assert c.execute(
            "SELECT source_snapshot_id FROM football.product_team_match_history"
        ).fetchone() == (old_source,)
        unqualified = OperationalProviderSync(c, tmp_path, provider_code="pitchapi")
        payload = {"data": {"matches": [{"id": "m_Oldsrc", "home": {"id": "t_Oldsrc"}}]}}
        raw = json.dumps(payload).encode()
        prior = unqualified._record_response(
            "old-result",
            PitchApiResponse(
                "test", datetime.now(UTC), hashlib.sha256(raw).hexdigest(), raw, payload
            ),
        )
        c.execute(
            "UPDATE football.product_team_match_history SET source_provider_code='pitchapi',"
            "source_snapshot_id=%s",
            (prior,),
        )
        denied = _cutoff(c)
        assert _eligible(c, denied) == []
        assert sync._insert_qualified_history(row, fixture, snapshot) == 1
        assert len(_eligible(c, _cutoff(c))) == 1
        assert _eligible(c, denied) == []
        assert sync._insert_qualified_history(row, fixture, snapshot) == 0
        assert c.execute("SELECT count(*) FROM football.product_team_match_history").fetchone() == (
            1,
        )


def test_history_qualification_lock_count_is_constant_at_scale() -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        connection.execute(
            "SELECT football.record_product_history_decision(gen_random_uuid()) "
            "FROM generate_series(1, 10000)"
        )
        locks = connection.execute(
            "SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'"
        ).fetchone()
        assert locks == (1,)


def test_scoped_history_preserves_admission_and_revocation_cutoffs(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        fixture = connection.execute(
            "SELECT fixture_id FROM football.product_team_match_history"
        ).fetchone()
        assert fixture is not None
        keys = [fixture[0], fixture[0], uuid4()]
        before = _cutoff(connection)
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        admitted = _cutoff(connection)
        connection.execute("UPDATE football.team_provider_mappings SET mapping_confidence=0.5")
        revoked = _cutoff(connection)
        for cutoff, expected_count in ((before, 0), (admitted, 1), (revoked, 0)):
            scoped = connection.execute(
                "SELECT * FROM football.product_eligible_fixture_history_at(%s,%s::uuid[])",
                (cutoff, keys),
            ).fetchall()
            assert len(scoped) == expected_count
            assert (
                scoped
                == connection.execute(
                    "SELECT * FROM football.product_eligible_history_at(%s) WHERE fixture_id=%s",
                    (cutoff, fixture[0]),
                ).fetchall()
            )


@pytest.mark.parametrize("scope", ["", "  ", "Unknown", " World ", " unknown "])
def test_canonical_competition_rejects_geography_placeholders(tmp_path: Path, scope: str) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute(
                "UPDATE football.product_competitions SET geographic_scope=%s", (scope,)
            )


def test_historical_replay_cannot_replace_conflicting_canonical_geography(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        competition = connection.execute(
            "SELECT competition_id FROM football.product_team_match_history"
        ).fetchone()
        assert competition is not None
        match = parse_csv_resource(
            b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\nE0,01/08/2026,Home,Away,2,1\n",
            source_path="test/season.csv",
            season="2026",
            country_hint="England",
        )[0]
        store = HistoricalBackfillStore(
            connection, "football_data_uk", "Football Data", "test-v1", data_root=tmp_path
        )
        with pytest.raises(ValueError, match="conflicting canonical competition geography"):
            store._ensure_geography(competition[0], replace(match, country="France"))
        assert connection.execute(
            "SELECT geographic_scope FROM football.product_competitions WHERE competition_id=%s",
            (competition[0],),
        ).fetchone() == ("England",)


def test_review_candidate_materializes_qualified_history_without_admitting_source(
    tmp_path: Path,
) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path, exact=True)
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        history = connection.execute(
            "SELECT fixture_id,kickoff_at,source_snapshot_id "
            "FROM football.product_team_match_history"
        ).fetchone()
        assert history is not None
        source = PitchApiFixture(
            "m_Revw01",
            "l_Revw01",
            "t_Home01",
            "t_Away01",
            "Home",
            "Away",
            history[1],
            "FINISHED",
            "Full Time",
            2,
            1,
            None,
            None,
            None,
            None,
            datetime.now(UTC),
            "Premier League",
            "REGULATION_90",
        )
        sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
        payload = {
            "data": {
                "matches": [
                    {
                        "id": "m_Revw01",
                        "league": {"id": "l_Revw01", "name": "Premier League"},
                        "home_team": {"id": "t_Home01", "name": "Home"},
                        "away_team": {"id": "t_Away01", "name": "Away"},
                        "time_utc": source.kickoff_at.isoformat(),
                        "status": "finished",
                        "score_home": 2,
                        "score_away": 1,
                    }
                ]
            }
        }
        raw = json.dumps(payload).encode()
        snapshot = sync._record_response(
            "review-candidate",
            PitchApiResponse(
                "test", source.observed_at, hashlib.sha256(raw).hexdigest(), raw, payload["data"]
            ),
        )
        assert sync._reconcile_exact_fixture(source, snapshot) is None
        assert connection.execute(
            "SELECT identity_status FROM football.product_fixtures WHERE fixture_id=%s",
            (history[0],),
        ).fetchone() == ("VERIFIED",)
        assert connection.execute(
            "SELECT disposition FROM football.product_provider_mapping_decisions "
            "WHERE provider_match_id='m_Revw01'"
        ).fetchone() == ("REVIEW_REQUIRED",)
        assert (
            sync._season_qualification(snapshot, [source], SyncCounts(unmatched=1))["status"]
            == "BLOCKED_IDENTITY"
        )


def test_season_with_only_unqualified_future_fixtures_cannot_complete(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        payload = {
            "data": {
                "leagues": [{"id": "l_Futu01", "country_code": "ENG"}],
                "matches": [
                    {
                        "id": "m_Futu01",
                        "league": {"id": "l_Futu01", "name": "Test League"},
                        "home_team": {"id": "t_FutuH1", "name": "Home"},
                        "away_team": {"id": "t_FutuA1", "name": "Away"},
                        "time_utc": (now + timedelta(days=1)).isoformat(),
                        "status": "scheduled",
                    }
                ],
            }
        }
        raw = json.dumps(payload).encode()
        response = PitchApiResponse(
            "test", now, hashlib.sha256(raw).hexdigest(), raw, payload["data"]
        )
        sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
        snapshot = sync._record_response("league-l_Futu01-2026", response)
        rows = normalize_pitchapi_matches(response)
        assert len(rows) == 1
        fixture = sync._create_provider_scoped_fixture(rows[0], snapshot, season_label="2026")
        assert fixture is not None
        sync._store_observation(rows[0], snapshot, fixture)
        assert sync._season_qualification(snapshot, rows, SyncCounts(matched=1))["status"] == (
            "BLOCKED_IDENTITY"
        )


def test_history_diagnostics_replay_admission_cutoff_after_revocation(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        fixture = uuid4()
        connection.execute(
            """INSERT INTO football.matches (id,competition_id,season_id)
               SELECT %s,competition_id,season_id FROM football.matches LIMIT 1""",
            (fixture,),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures (
                 fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                 forecast_availability,updated_at)
               SELECT %s,competition_id,home_team_id,away_team_id,now()+interval '1 day',
                      'SCHEDULED','NOT_ENOUGH_HISTORY',now()
               FROM football.product_team_match_history LIMIT 1""",
            (fixture,),
        )
        before = _cutoff(connection)
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        admitted = _cutoff(connection)
        connection.execute("UPDATE football.team_provider_mappings SET mapping_confidence=0.5")
        revoked = _cutoff(connection)
        counts = []
        for cutoff in (before, admitted, revoked):
            report = history_coverage(connection, cutoff)
            row = next(f for f in report["upcoming_fixtures"] if f["fixture_id"] == str(fixture))
            counts.append((row["home_history"], row["away_history"], row["qualified_h2h"]))
            assert row["reason"] == "HOME_HISTORY_BELOW_CHAMPION_MINIMUM"
        assert counts == [(0, 0, 0), (1, 1, 1), (0, 0, 0)]


def test_proven_origin_method_repair_appends_mapping_without_backdating(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        connection.execute(
            "UPDATE football.competition_provider_mappings SET mapping_method='explicit_crosswalk' "
            "WHERE provider_competition_id='E0' AND valid_to IS NULL"
        )
        before = _cutoff(connection)
        row = connection.execute(
            """SELECT m.id,m.competition_id,m.provider_id,p.code,m.provider_competition_id,
                      m.mapping_method,m.source_snapshot_id,m.first_seen_at,m.last_seen_at,
                      c.name,c.country FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               JOIN football.product_competitions c USING(competition_id)
               WHERE p.code='football_data_uk' AND m.provider_competition_id='E0'
                 AND m.valid_to IS NULL"""
        ).fetchone()
        assert row is not None
        mapping = MappingRecord(*row)
        _revise_mapping(
            connection, "competition", mapping, _cutoff(connection), mapping_method="deterministic"
        )
        assert connection.execute(
            "SELECT mapping_method,valid_to IS NULL FROM football.competition_provider_mappings "
            "WHERE provider_competition_id='E0' ORDER BY created_at,id"
        ).fetchall() == [("explicit_crosswalk", False), ("deterministic", True)]
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert len(_eligible(connection, _cutoff(connection))) == 1
        assert _eligible(connection, before) == []


def test_admissions_promotions_revocations_are_prospective_and_idempotent(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        before = _cutoff(connection)
        assert _eligible(connection, before) == []
        decisions = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert [decision["disposition"] for decision in decisions] == ["ORIGIN_ANCHOR"] * 3
        admitted = _cutoff(connection)
        original = _eligible(connection, admitted)
        assert len(original) == 1
        assert _eligible(connection, before) == []
        count = connection.execute(
            "SELECT count(*) FROM football.product_identity_admissions"
        ).fetchone()
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert (
            connection.execute(
                "SELECT count(*) FROM football.product_identity_admissions"
            ).fetchone()
            == count
        )
        connection.execute("UPDATE football.team_provider_mappings SET mapping_confidence = 0.5")
        revoked = _cutoff(connection)
        assert _eligible(connection, revoked) == []
        assert _eligible(connection, admitted) == original
        connection.execute("UPDATE football.team_provider_mappings SET mapping_confidence = 1")
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        promoted = _cutoff(connection)
        assert _eligible(connection, promoted) == original
        assert _eligible(connection, revoked) == []
        assert _eligible(connection, admitted) == original
        assert _eligible(connection, before) == []
        connection.execute("UPDATE football.source_snapshots SET status = 'quarantined'")
        assert _eligible(connection, _cutoff(connection)) == []
        assert _eligible(connection, promoted) == original
        assert connection.execute(
            """SELECT DISTINCT source_observed_at FROM football.product_identity_admissions
               WHERE disposition = 'ORIGIN_ANCHOR'"""
        ).fetchall() == [(datetime(2026, 9, 1, tzinfo=UTC),)]
        with pytest.raises(psycopg.Error, match="append-only"), connection.transaction():
            connection.execute(
                """UPDATE football.product_identity_admissions
                   SET decided_at = decided_at - interval '1 year'"""
            )
        with pytest.raises(psycopg.Error, match="append-only"), connection.transaction():
            connection.execute("DELETE FROM football.product_match_history_decisions")


def test_tampering_and_unproven_identifiers_do_not_gain_eligibility(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        admitted = _cutoff(connection)
        original = _eligible(connection, admitted)
        assert len(original) == 1
        (tmp_path / "raw/season.csv").write_bytes(b"tampered")
        decisions = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert {decision["disposition"] for decision in decisions} == {"UNRESOLVED"}
        assert _eligible(connection, _cutoff(connection)) == []
        assert _eligible(connection, admitted) == original
        row = connection.execute(
            "SELECT min(decided_at) FROM football.product_identity_admissions"
        ).fetchone()
        assert row is not None and row[0] > datetime.now(UTC) - timedelta(minutes=1)


def test_operator_revocation_survives_automatic_readmission(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        admitted = _cutoff(connection)
        original = _eligible(connection, admitted)
        connection.execute(
            """INSERT INTO football.product_identity_admissions (
                   entity_type, mapping_id, canonical_id, provider_code, provider_entity_id,
                   disposition, reason, source_snapshot_id, source_observed_at,
                   evidence, evidence_sha256, decided_at)
               SELECT entity_type, mapping_id, canonical_id, provider_code, provider_entity_id,
                      'REVOKED', 'OPERATOR_REVOKED', source_snapshot_id, source_observed_at,
                      evidence, evidence_sha256, '2000-01-01'::timestamptz
               FROM football.product_identity_admissions WHERE entity_type = 'team' LIMIT 1"""
        )
        revoked = _cutoff(connection)
        count = connection.execute(
            "SELECT count(*) FROM football.product_identity_admissions"
        ).fetchone()
        decisions = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert any(decision["disposition"] == "REVOKED" for decision in decisions)
        assert _eligible(connection, _cutoff(connection)) == []
        assert _eligible(connection, admitted) == original
        assert _eligible(connection, revoked) == []
        report = audit_report(connection, tmp_path)
        assert report["mapping_classifications"]["REVOKED"] >= 1
        assert report["currently_admitted_mapping_count"] >= 2
        assert report["status"] == "FAIL"
        assert (
            connection.execute(
                "SELECT count(*) FROM football.product_identity_admissions"
            ).fetchone()
            == count
        )
        assert connection.execute(
            "SELECT min(decided_at) FROM football.product_identity_admissions"
        ).fetchone()[0] > datetime.now(UTC) - timedelta(minutes=1)


def test_legacy_registration_remains_unverified_and_unchanged(tmp_path: Path) -> None:
    import hashlib

    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        legacy_path = "raw/season.csv"
        # Model a pre-guard legacy registration; new path digests are rejected by a trigger.
        with legacy_path_digest(connection):
            connection.execute(
                """UPDATE football.source_snapshots SET source_identity = %s,
                   source_revision = 'legacy',
                   manifest_path = %s, manifest_sha256 = %s
                   WHERE source_identity = 'test/season.csv'
                     AND source_revision LIKE 'manifest-v1:test:%%'""",
                (
                    f"legacy/{uuid4()}",
                    legacy_path,
                    hashlib.sha256(legacy_path.encode()).hexdigest(),
                ),
            )
        registration = connection.execute(
            "SELECT to_jsonb(s) FROM football.source_snapshots s"
        ).fetchall()
        before = _cutoff(connection)
        decisions = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert {d["disposition"] for d in decisions} == {"ORIGIN_ANCHOR"}
        assert {d["evidence"]["manifest_classification"] for d in decisions} == {
            "LEGACY_MANIFEST_UNVERIFIED"
        }
        assert _eligible(connection, before) == []
        assert len(_eligible(connection, _cutoff(connection))) == 1
        report = audit_report(connection, tmp_path)
        assert report["manifest_classifications"]["LEGACY_MANIFEST_UNVERIFIED"] >= 3
        assert report["legacy_manifest_unverified_snapshots"]["football_data_uk"] >= 1
        admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert (
            connection.execute("SELECT to_jsonb(s) FROM football.source_snapshots s").fetchall()
            == registration
        )
        (tmp_path / legacy_path).write_bytes(b"tampered")
        decisions = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert {d["disposition"] for d in decisions} == {"UNRESOLVED"}
        assert _eligible(connection, _cutoff(connection)) == []
        assert (
            connection.execute("SELECT to_jsonb(s) FROM football.source_snapshots s").fetchall()
            == registration
        )


def test_duplicate_team_aliases_emit_one_conservative_history_decision(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        _history(c, tmp_path)
        admit_provider_mappings(c, tmp_path, "football_data_uk")
        admitted = _cutoff(c)
        fixture = c.execute(
            "SELECT fixture_id FROM football.product_team_match_history "
            "WHERE source_provider_code='football_data_uk' "
            "AND kickoff_at::date='2026-08-01' AND home_goals=2 AND away_goals=1"
        ).fetchone()[0]
        c.execute(
            """INSERT INTO football.team_provider_mappings (
                 team_id,provider_id,provider_team_id,first_seen_at,last_seen_at,
                 mapping_method,mapping_confidence,source_snapshot_id)
               SELECT mapping.team_id,mapping.provider_id,'unproven alias',
                      mapping.first_seen_at,mapping.last_seen_at,
                      'explicit_crosswalk',1,mapping.source_snapshot_id
               FROM football.team_provider_mappings mapping
               JOIN football.product_team_match_history history
                 ON history.home_team_id=mapping.team_id
               JOIN football.providers provider ON provider.id=mapping.provider_id
               WHERE history.fixture_id=%s AND provider.code='football_data_uk'
                 AND mapping.valid_to IS NULL""",
            (fixture,),
        )
        before = c.execute(
            "SELECT count(*) FROM football.product_match_history_decisions"
        ).fetchone()
        c.execute("SELECT football.record_product_history_decision(%s)", (fixture,))
        after = c.execute(
            "SELECT count(*) FROM football.product_match_history_decisions"
        ).fetchone()
        c.execute("SELECT football.record_product_history_decision(%s)", (fixture,))
        assert (
            c.execute("SELECT count(*) FROM football.product_match_history_decisions").fetchone()
            == after
        )
        assert after[0] - before[0] <= 1
        assert _eligible(c, _cutoff(c)) == []
        assert len(_eligible(c, admitted)) == 1


def test_replayed_identical_facts_use_original_observation_lineage(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        # A second immutable acquisition may contain exactly the same facts.
        payload = json.loads(
            (
                sync.data_root
                / c.execute(
                    "SELECT manifest_path FROM football.source_snapshots WHERE id=%s", (snapshot,)
                ).fetchone()[0]
            ).read_text()
        )
        raw = json.dumps(payload).encode()
        response = FotmobResponse(
            "league", datetime.now(UTC), hashlib.sha256(raw).hexdigest(), raw, payload
        )
        newer = sync._record_response("league-catalogue-47", response)
        assert newer != snapshot
        before = c.execute(
            "SELECT count(*) FROM football.product_provider_fixture_observations"
        ).fetchone()
        sync._store_observation(row, newer, fixture)
        assert (
            c.execute(
                "SELECT count(*) FROM football.product_provider_fixture_observations"
            ).fetchone()
            == before
        )
        assert (
            sync._season_qualification(newer, [row], SyncCounts(matched=1))["status"] == "COMPLETED"
        )
        wrong = replace(row, provider_home_team_id="wrong")
        assert (
            sync._season_qualification(newer, [wrong], SyncCounts(matched=1))["status"]
            == "BLOCKED_IDENTITY"
        )


def test_review_reconciles_all_retained_members_before_history_and_retries(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        member = uuid4()
        c.execute(
            """INSERT INTO football.matches (id,competition_id,season_id)
               SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s""",
            (member, fixture),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (
                 fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                 home_score,away_score,identity_status,forecast_availability,updated_at)
               SELECT %s,competition_id,home_team_id,away_team_id,kickoff_at,status,
                      home_score,away_score,'PROVISIONAL','SOURCE_DATA_INCOMPLETE',updated_at
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (member, fixture),
        )
        # Reproduce a legacy member whose stored history conflicts with its new representative.
        c.execute(
            """INSERT INTO football.product_team_match_history (
                 fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,
                 away_goals,source_provider_code,source_snapshot_id,source_kickoff_precision)
               SELECT %s,competition_id,home_team_id,away_team_id,kickoff_at+interval '1 minute',
                      home_goals,away_goals,'fotmob',%s,source_kickoff_precision
               FROM football.product_team_match_history WHERE fixture_id=%s""",
            (member, snapshot, fixture),
        )
        c.execute(
            "UPDATE football.product_team_match_history SET kickoff_at=%s WHERE fixture_id=%s",
            (row.kickoff_at, member),
        )
        sync._store_observation(row, snapshot, member)
        sync.apply_reviewed_mapping(
            row.provider_match_id, fixture, source_snapshot_id=snapshot, competition_only=True
        )
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        resolutions = c.execute(
            "SELECT count(*) FROM football.fixture_identity_resolutions"
        ).fetchone()
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        assert (
            c.execute("SELECT count(*) FROM football.fixture_identity_resolutions").fetchone()
            == resolutions
        )
        assert c.execute(
            """SELECT representative_fixture_id FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=%s AND active""",
            (member,),
        ).fetchone() == (fixture,)
        assert c.execute("SELECT count(*) FROM football.product_team_match_history").fetchone() == (
            2,
        )
        assert len(_eligible(c, _cutoff(c))) == 1


def test_team_review_uses_qualified_date_only_result_without_changing_history_time(
    tmp_path: Path,
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        midnight = row.kickoff_at.replace(hour=0, minute=0, second=0, microsecond=0)
        c.execute(
            """UPDATE football.product_team_match_history SET kickoff_at=%s,
               source_kickoff_precision='DATE_ONLY' WHERE fixture_id=%s""",
            (midnight, fixture),
        )
        c.execute(
            "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
            (midnight, fixture),
        )
        sync.apply_reviewed_mapping(
            row.provider_match_id,
            fixture,
            source_snapshot_id=snapshot,
        )
        assert c.execute(
            """SELECT kickoff_at,source_kickoff_precision
               FROM football.product_team_match_history WHERE fixture_id=%s""",
            (fixture,),
        ).fetchone() == (midnight, "DATE_ONLY")
        with pytest.raises(ValueError, match="kickoff"):
            sync._validate_reviewed_context(
                replace(row, kickoff_at=row.kickoff_at + timedelta(days=1)),
                (
                    fixture,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    "FINISHED",
                    2,
                    1,
                    midnight,
                    "VERIFIED",
                    "DATE_ONLY",
                ),
            )


def test_admitted_native_ids_release_only_the_old_single_member_identity_quarantine(
    tmp_path: Path,
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        admitted = _cutoff(c)
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                 canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                 resolution_status,resolution_reason,evidence_json,evidence_sha256,
                 resolution_version,active,created_at)
               VALUES (%s,%s,%s,'AMBIGUOUS_QUARANTINED','PROVISIONAL_PROVIDER_IDENTITY',
                       jsonb_build_object('member_fixture_ids',jsonb_build_array(%s::text)),
                       %s,'test-old-quarantine',true,clock_timestamp())""",
            (fixture, fixture, fixture, fixture, "a" * 64),
        )
        blocked = _cutoff(c)
        assert _eligible(c, blocked) == []
        sync._reconcile_retained_members(row, fixture, snapshot)
        assert len(_eligible(c, _cutoff(c))) == 1
        assert _eligible(c, blocked) == []
        assert len(_eligible(c, admitted)) == 1
        events = c.execute("SELECT count(*) FROM football.fixture_identity_resolutions").fetchone()
        sync._reconcile_retained_members(row, fixture, snapshot)
        assert (
            c.execute("SELECT count(*) FROM football.fixture_identity_resolutions").fetchone()
            == events
        )
        c.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE member_fixture_id=%s""",
            (fixture,),
        )
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                 canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                 resolution_status,resolution_reason,evidence_json,evidence_sha256,
                 resolution_version,active,created_at)
               VALUES (%s,%s,%s,'AMBIGUOUS_QUARANTINED','CONFLICTING_PROVIDER_RESULTS',
                       jsonb_build_object('member_fixture_ids',jsonb_build_array(%s::text)),
                       %s,'test-real-conflict',true,clock_timestamp())""",
            (fixture, fixture, fixture, fixture, "b" * 64),
        )
        sync._reconcile_retained_members(row, fixture, snapshot)
        assert _eligible(c, _cutoff(c)) == []


def test_scope_cannot_claim_another_sources_conflicting_result_as_qualified(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        conflict = replace(row, home_score=3)
        sync._store_observation(conflict, snapshot, fixture)
        report = sync._season_qualification(snapshot, [conflict], SyncCounts(matched=1))
        assert report["status"] == "BLOCKED_RESULT_CONFLICT"
        assert report["qualified_results"] == 0
        assert (
            sync._season_qualification(uuid4(), [row], SyncCounts(matched=1))["status"]
            == "BLOCKED_IDENTITY"
        )


def test_season_qualification_uses_database_knowledge_clock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product import (
        operational_details,
        operational_identity,
        operational_seasons,
    )

    class BehindClock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return datetime.now(UTC) - timedelta(days=1)

    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        for layer in (operational_details, operational_identity, operational_seasons):
            monkeypatch.setattr(layer, "datetime", BehindClock, raising=False)
        report = sync._season_qualification(snapshot, [row], SyncCounts(matched=1))
        assert report["status"] == "COMPLETED" and report["qualified_results"] == 1


@pytest.mark.parametrize("status", ["AWARDED", "ABANDONED", "CANCELLED"])
def test_non_played_terminal_status_excludes_history_prospectively(
    tmp_path: Path, status: str
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        _history(c, tmp_path)
        admit_provider_mappings(c, tmp_path, "football_data_uk")
        fixture = c.execute(
            "SELECT fixture_id FROM football.product_team_match_history "
            "WHERE source_provider_code='football_data_uk' AND kickoff_at::date='2026-08-01' "
            "AND home_goals=2 AND away_goals=1"
        ).fetchone()[0]
        sync = OperationalProviderSync(c, tmp_path, provider_code="fotmob")
        sync._materialize_history_fixture(fixture, _cutoff(c))
        original = c.execute(
            "SELECT to_jsonb(h) FROM football.product_team_match_history h WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        before = _cutoff(c)
        assert c.execute(
            "SELECT count(*) FROM football.product_eligible_fixture_history_at(%s,%s::uuid[])",
            (before, [fixture]),
        ).fetchone() == (1,)

        # A cancelled match has no score (product_fixtures_unplayed_score_check).
        c.execute(
            """UPDATE football.product_fixtures SET status=%s,
                   home_score=CASE WHEN %s='CANCELLED' THEN NULL ELSE home_score END,
                   away_score=CASE WHEN %s='CANCELLED' THEN NULL ELSE away_score END
               WHERE fixture_id=%s""",
            (status, status, status, fixture),
        )
        after = _cutoff(c)

        assert c.execute(
            "SELECT count(*) FROM football.product_eligible_fixture_history_at(%s,%s::uuid[])",
            (after, [fixture]),
        ).fetchone() == (0,)
        assert c.execute(
            "SELECT count(*) FROM football.product_eligible_fixture_history_at(%s,%s::uuid[])",
            (before, [fixture]),
        ).fetchone() == (1,)
        decisions = c.execute(
            "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        c.execute("SELECT football.record_product_history_decision(%s)", (fixture,))
        assert (
            c.execute(
                "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s",
                (fixture,),
            ).fetchone()
            == decisions
        )
        assert (
            c.execute(
                "SELECT to_jsonb(h) FROM football.product_team_match_history h WHERE fixture_id=%s",
                (fixture,),
            ).fetchone()
            == original
        )


def test_retained_replay_reconciles_admitted_members_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        sync.apply_reviewed_mapping(row.provider_match_id, fixture, source_snapshot_id=snapshot)
        member = uuid4()
        c.execute(
            """INSERT INTO football.matches(id,competition_id,season_id)
               SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s""",
            (member, fixture),
        )
        c.execute(
            """INSERT INTO football.product_fixtures(
                 fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                 home_score,away_score,identity_status,forecast_availability,updated_at)
               SELECT %s,competition_id,home_team_id,away_team_id,kickoff_at,status,
                      home_score,away_score,'PROVISIONAL','SOURCE_DATA_INCOMPLETE',updated_at
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (member, fixture),
        )
        sync._store_observation(row, snapshot, member)
        before = _cutoff(c)
        history = _eligible(c, before)
        # Keep the production replay's transaction boundaries inside this test's rollback.
        monkeypatch.setattr(c, "commit", lambda: None)
        assert sync.reconcile_stored_observations(create_missing=True) > 0
        assert c.execute(
            """SELECT representative_fixture_id FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=%s AND active AND resolution_status='DUPLICATE_RESOLVED'""",
            (member,),
        ).fetchone() == (fixture,)
        decisions = c.execute(
            "SELECT count(*) FROM football.fixture_identity_resolutions"
        ).fetchone()
        observations = c.execute(
            "SELECT count(*) FROM football.product_provider_fixture_observations"
        ).fetchone()
        sync.reconcile_stored_observations(create_missing=True)
        assert (
            c.execute("SELECT count(*) FROM football.fixture_identity_resolutions").fetchone()
            == decisions
        )
        assert (
            c.execute(
                "SELECT count(*) FROM football.product_provider_fixture_observations"
            ).fetchone()
            == observations
        )
        assert _eligible(c, before) == history
        assert c.execute(
            "SELECT count(*) FROM football.product_fixtures WHERE fixture_id=ANY(%s::uuid[])",
            ([member, fixture],),
        ).fetchone() == (2,)


def test_serving_competition_alias_requires_admission_and_keeps_provisional_identity(
    tmp_path: Path,
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        member = sync._create_provider_scoped_fixture(row, snapshot, season_label="2026/2027")
        assert member is not None and member != fixture
        sync._store_observation(row, snapshot, member)
        original = c.execute(
            "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s",
            (member,),
        ).fetchone()
        assert (
            c.execute(
                "SELECT competition_id FROM football.product_serving_fixtures WHERE fixture_id=%s",
                (member,),
            ).fetchone()
            == original
        )
        sync.apply_reviewed_mapping(
            row.provider_match_id, fixture, source_snapshot_id=snapshot, competition_only=True
        )
        canonical = c.execute(
            "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        # More provider observations cannot multiply the serving population.
        sync._store_observation(replace(row, minute=91), snapshot, member)
        assert c.execute(
            "SELECT competition_id,identity_status FROM football.product_serving_fixtures "
            "WHERE fixture_id=%s",
            (member,),
        ).fetchall() == [(canonical[0], "PROVISIONAL")]
        assert (
            c.execute(
                "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s",
                (member,),
            ).fetchone()
            == original
        )
        assert c.execute(
            "SELECT count(*) FROM football.product_identity_admissions "
            "WHERE provider_code='fotmob' AND entity_type='team'"
        ).fetchone() == (0,)
        # A competition admission alone does not prove match equivalence.
        assert c.execute(
            "SELECT count(*) FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            ([fixture, member],),
        ).fetchone() == (2,)


@pytest.mark.parametrize(
    ("status", "active", "self_reference", "future", "visible"),
    [
        ("DUPLICATE_RESOLVED", True, False, False, False),
        ("DUPLICATE_RESOLVED", False, False, False, True),
        ("DUPLICATE_RESOLVED", True, True, False, True),
        ("DUPLICATE_RESOLVED", True, False, True, True),
        ("UNIQUE", True, False, False, True),
        ("AMBIGUOUS_QUARANTINED", True, False, False, True),
        ("IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED", True, False, False, True),
    ],
)
def test_serving_suppresses_only_current_proven_duplicate_members(
    tmp_path: Path,
    status: str,
    active: bool,
    self_reference: bool,
    future: bool,
    visible: bool,
) -> None:
    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync, fixture, snapshot, row = _review_pair(c, tmp_path)
        member = sync._create_provider_scoped_fixture(row, snapshot, season_label="2026/2027")
        assert member is not None and member != fixture
        sync._store_observation(row, snapshot, member)
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions(
                 canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                 resolution_status,resolution_reason,evidence_json,evidence_sha256,
                 resolution_version,active,created_at)
               VALUES(%s,%s,%s,%s,'Reviewed fixture-only evidence','{}',%s,
                      'reviewed-fixture:test',%s,clock_timestamp()+%s::interval)""",
            (
                fixture,
                member,
                member if self_reference else fixture,
                status,
                "a" * 64,
                active,
                "1 day" if future else "0 seconds",
            ),
        )
        assert (
            bool(
                c.execute(
                    "SELECT 1 FROM football.product_serving_fixtures WHERE fixture_id=%s", (member,)
                ).fetchone()
            )
            is visible
        )
        assert c.execute(
            "SELECT count(*) FROM football.product_fixtures WHERE fixture_id=ANY(%s::uuid[])",
            ([fixture, member],),
        ).fetchone() == (2,)
        assert c.execute(
            "SELECT count(*) FROM football.product_identity_admissions "
            "WHERE provider_code='fotmob' AND disposition IN ('CROSSWALK','ORIGIN_ANCHOR')"
        ).fetchone() == (0,)


def test_correcting_the_displayed_country_keeps_origin_anchors(tmp_path: Path) -> None:
    """A team first filed under one country keeps its ID's origin when country is corrected."""
    with psycopg.connect(DATABASE_URL) as connection, connection.transaction(force_rollback=True):
        _history(connection, tmp_path)
        first = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        anchors = {d["provider_id"]: d["disposition"] for d in first if d["entity_type"] == "team"}
        assert anchors == {"Home": "ORIGIN_ANCHOR", "Away": "ORIGIN_ANCHOR"}
        connection.execute(
            "UPDATE football.product_teams SET country='Wales' "
            "WHERE team_id IN (SELECT team_id FROM football.team_provider_mappings)"
        )
        assert connection.execute(
            "SELECT DISTINCT country, origin_country FROM football.product_teams "
            "WHERE team_id IN (SELECT team_id FROM football.team_provider_mappings)"
        ).fetchall() == [("Wales", "England")]
        again = admit_provider_mappings(connection, tmp_path, "football_data_uk")
        assert {
            d["provider_id"]: d["disposition"] for d in again if d["entity_type"] == "team"
        } == anchors


def test_admit_provider_mappings_skips_lock_for_unchanged_and_admits_changed(
    tmp_path: Path,
) -> None:
    """Unchanged mappings across providers acquire zero admission locks; changed ones re-admit."""
    from football.product.domain import stable_id
    from football.storage.locks import lock_wait_stats

    from tests.integration.historical_source_fixture import test_snapshot
    from tests.integration.test_team_identity_correction import isolated_database

    now = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    with isolated_database() as url, psycopg.connect(url) as conn:
        af_payload = {
            "response": [
                {
                    "league": {"id": 39, "country": "England", "season": 2026},
                    "teams": {
                        "home": {"id": 7000 + i, "name": f"AF Home {i}"},
                        "away": {"id": 8000 + i, "name": f"AF Away {i}"},
                    },
                }
                for i in range(60)
            ]
        }
        fd_payload = {
            "matches": [
                {
                    "id": 9000 + i,
                    "utcDate": now.isoformat(),
                    "area": {"name": "England"},
                    "competition": {"id": 2021, "code": "PL", "name": "Premier League"},
                    "homeTeam": {"id": 10000 + i, "name": f"FD Home {i}"},
                    "awayTeam": {"id": 11000 + i, "name": f"FD Away {i}"},
                }
                for i in range(10)
            ]
        }
        af_store = HistoricalBackfillStore(conn, "api_football", "API-Football", "test-v1")
        af_snap = test_snapshot(
            af_store,
            tmp_path,
            source_identity="admission/af",
            source_revision="test",
            acquired_at=now,
            manifest_path="raw/af_batch.json",
            payload=json.dumps(af_payload).encode(),
        )
        fd_store = HistoricalBackfillStore(
            conn, "football_data_org", "Football-Data.org", "test-v1"
        )
        fd_snap = test_snapshot(
            fd_store,
            tmp_path,
            source_identity="admission/fd",
            source_revision="test",
            acquired_at=now,
            manifest_path="raw/fd_batch.json",
            payload=json.dumps(fd_payload).encode(),
        )
        providers = dict(
            conn.execute(
                "SELECT code, id FROM football.providers "
                "WHERE code IN ('api_football', 'football_data_org')"
            ).fetchall()
        )
        changed_mapping_id = None
        for i in range(120):
            ext_id = str(7000 + i if i < 60 else 8000 + (i - 60))
            team_id = stable_id("team", "api_football", ext_id)
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
            conn.execute(
                "INSERT INTO football.product_teams (team_id, name, country, updated_at) "
                "VALUES (%s, %s, 'England', %s)",
                (team_id, f"AF Team {i}", now),
            )
            mid = uuid4()
            if i == 0:
                changed_mapping_id = mid
            conn.execute(
                """INSERT INTO football.team_provider_mappings
                   (id, team_id, provider_id, provider_team_id, mapping_method,
                    mapping_confidence, source_snapshot_id, valid_from, first_seen_at,
                    last_seen_at)
                   VALUES (%s, %s, %s, %s, 'deterministic', 1.0, %s, %s, %s, %s)""",
                (mid, team_id, providers["api_football"], ext_id, af_snap, now, now, now),
            )
        for i in range(10):
            ext_id = str(10000 + i)
            team_id = stable_id("team", "football_data_org", ext_id)
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
            conn.execute(
                "INSERT INTO football.product_teams (team_id, name, country, updated_at) "
                "VALUES (%s, %s, 'England', %s)",
                (team_id, f"FD Team {i}", now),
            )
            conn.execute(
                """INSERT INTO football.team_provider_mappings
                   (id, team_id, provider_id, provider_team_id, mapping_method,
                    mapping_confidence, source_snapshot_id, valid_from, first_seen_at,
                    last_seen_at)
                   VALUES (%s, %s, %s, %s, 'deterministic', 1.0, %s, %s, %s, %s)""",
                (uuid4(), team_id, providers["football_data_org"], ext_id, fd_snap, now, now, now),
            )
        conn.commit()

        # Cold admission: 120 AF mappings (50+50+20) + 10 FD mappings (1 chunk).
        before_cold = lock_wait_stats()
        af_first = admit_provider_mappings(
            conn, tmp_path, "api_football", entity_types=("team",), commit_each=True
        )
        fd_first = admit_provider_mappings(
            conn, tmp_path, "football_data_org", entity_types=("team",), commit_each=True
        )
        after_cold = lock_wait_stats()
        assert len(af_first) == 120 and all(d["disposition"] == "ORIGIN_ANCHOR" for d in af_first)
        assert len(fd_first) == 10 and all(d["disposition"] == "ORIGIN_ANCHOR" for d in fd_first)
        assert int(after_cold["lock_acquisitions"]) - int(before_cold["lock_acquisitions"]) == 4

        # Second run with no changes: zero lock acquisitions for both providers.
        before_warm = lock_wait_stats()
        af_second = admit_provider_mappings(
            conn, tmp_path, "api_football", entity_types=("team",), commit_each=True
        )
        fd_second = admit_provider_mappings(
            conn, tmp_path, "football_data_org", entity_types=("team",), commit_each=True
        )
        after_warm = lock_wait_stats()
        assert int(after_warm["lock_acquisitions"]) - int(before_warm["lock_acquisitions"]) == 0
        assert af_second == af_first
        assert fd_second == fd_first

        # Change 1 mapping: only 1 lock acquisition for the changed mapping.
        conn.execute(
            "UPDATE football.team_provider_mappings SET mapping_confidence = 0.5 WHERE id = %s",
            (changed_mapping_id,),
        )
        conn.commit()
        before_change = lock_wait_stats()
        af_changed = admit_provider_mappings(
            conn, tmp_path, "api_football", entity_types=("team",), commit_each=True
        )
        after_change = lock_wait_stats()
        assert int(after_change["lock_acquisitions"]) - int(before_change["lock_acquisitions"]) == 1
        updated = [d for d in af_changed if d["mapping_id"] == str(changed_mapping_id)][0]
        assert updated["disposition"] == "UNRESOLVED"


def test_concurrent_provider_admissions_do_not_conflict(tmp_path: Path) -> None:
    """Two providers admitting concurrently on separate connections produce clean decisions."""
    import threading

    from tests.integration.test_team_identity_correction import isolated_database, seed

    with isolated_database() as url, psycopg.connect(url) as conn:
        seed(conn, tmp_path)
        conn.execute("UPDATE football.team_provider_mappings SET mapping_confidence = 0.9")
        conn.execute("UPDATE football.team_provider_mappings SET mapping_confidence = 1.0")
        conn.commit()

        errors: list[Exception] = []
        results: dict[str, list[dict[str, Any]]] = {}

        def run_provider(provider: str) -> None:
            try:
                with psycopg.connect(url) as worker:
                    results[provider] = admit_provider_mappings(
                        worker, tmp_path, provider, commit_each=True
                    )
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=run_provider, args=("api_football",))
        t2 = threading.Thread(target=run_provider, args=("football_data_org",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert errors == []
        assert len(results["api_football"]) > 0
        assert len(results["football_data_org"]) > 0
