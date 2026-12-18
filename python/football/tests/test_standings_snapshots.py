"""Focused tests for historical standings snapshots, ingestion, backfill, and reconstruction."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.fixture_attribution import fixture_attribution
from football.product.standings_backfill import (
    backfill_standings_from_source_snapshots,
    reconstruct_historical_standings_snapshot,
)
from football.product.standings_snapshots import (
    StandingRowInput,
    parse_provider_timestamp,
    persist_standings_snapshot,
    validate_standing_table,
)
from football.product.sync import ProductSync
from psycopg.errors import RaiseException


def _row(
    team_id: UUID,
    position: int,
    *,
    played: int = 10,
    won: int = 6,
    drawn: int = 2,
    lost: int = 2,
    gf: int = 18,
    ga: int = 9,
    gd: int = 9,
    points: int = 20,
    updated: datetime | None = None,
) -> StandingRowInput:
    return StandingRowInput(
        team_id=team_id,
        position=position,
        played=played,
        won=won,
        drawn=drawn,
        lost=lost,
        goals_for=gf,
        goals_against=ga,
        goal_difference=gd,
        points=points,
        provider_updated_at=updated,
    )


def test_parse_provider_timestamp_preserves_utc_or_returns_none() -> None:
    assert parse_provider_timestamp("2026-11-20T14:30:00Z") == datetime(
        2026, 11, 20, 14, 30, tzinfo=UTC
    )
    assert parse_provider_timestamp("2026-11-20T16:30:00+02:00") == datetime(
        2026, 11, 20, 14, 30, tzinfo=UTC
    )
    assert parse_provider_timestamp("not-a-timestamp") is None
    assert parse_provider_timestamp(None) is None


def test_validate_standing_table_rejects_partial_and_inconsistent_tables() -> None:
    t1, t2, t3 = uuid4(), uuid4(), uuid4()
    ts = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)

    valid = validate_standing_table(
        "",
        "",
        [_row(t2, 2), _row(t1, 1, updated=ts)],
        season_label="2026",
    )
    assert valid is not None
    assert [r.position for r in valid.rows] == [1, 2]
    assert valid.provider_updated_at == ts

    # < 2 teams rejected
    assert validate_standing_table("", "", [_row(t1, 1)], season_label="2026") is None
    # Empty season rejected
    assert validate_standing_table("", "", [_row(t1, 1), _row(t2, 2)], season_label=" ") is None
    # Non-contiguous ranks (missing rank 2 -> partial provider table) rejected
    assert validate_standing_table("", "", [_row(t1, 1), _row(t3, 3)], season_label="2026") is None
    # Partial table starting at rank 7 rejected when stage is not a split lower-half group
    assert validate_standing_table("", "", [_row(t1, 7), _row(t2, 8)], season_label="2026") is None
    # Split lower-half stage (e.g. K League 1 Relegation Group ranks 7..8) accepted when contiguous
    relegation = validate_standing_table(
        "RELEGATION GROUP", "", [_row(t1, 7), _row(t2, 8)], season_label="2026"
    )
    assert relegation is not None
    assert [r.position for r in relegation.rows] == [7, 8]
    # Duplicate team rejected
    assert validate_standing_table("", "", [_row(t1, 1), _row(t1, 2)], season_label="2026") is None
    # Inconsistent W+D+L != played rejected
    assert (
        validate_standing_table("", "", [_row(t1, 1, played=11), _row(t2, 2)], season_label="2026")
        is None
    )
    # Inconsistent goal difference rejected
    assert (
        validate_standing_table("", "", [_row(t1, 1, gd=99), _row(t2, 2)], season_label="2026")
        is None
    )
    # Boolean masquerading as int rejected
    assert (
        validate_standing_table(
            "", "", [_row(t1, 1, points=cast(int, True)), _row(t2, 2)], season_label="2026"
        )
        is None
    )


def test_store_standings_preserves_existing_table_on_partial_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DummyCursor:
        def __enter__(self) -> DummyCursor:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, *_args: object) -> DummyCursor:
            return self

    class DummyConnection:
        def cursor(self) -> DummyCursor:
            return DummyCursor()

        def execute(self, *_args: object) -> DummyCursor:
            return DummyCursor()

    sync = ProductSync(
        cast(Any, DummyConnection()),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )
    reset_called = False

    def _fail_reset(_comp_id: UUID) -> None:
        nonlocal reset_called
        reset_called = True

    monkeypatch.setattr("football.product.sync_storage.acquire_locks", lambda *_a: None)
    monkeypatch.setattr(sync, "_competition_id", lambda *_a: uuid4())
    monkeypatch.setattr(sync, "_team_id", lambda *_a: uuid4())
    monkeypatch.setattr(sync, "_reset_standings", _fail_reset)

    # Partial response: only 1 row (rank 1), missing rank 2+.
    rows = [
        {
            "league": {
                "id": 39,
                "season": 2026,
                "country": "England",
                "standings": [
                    [
                        {
                            "rank": 1,
                            "team": {"id": 42, "name": "Arsenal"},
                            "points": 30,
                            "goalsDiff": 15,
                            "all": {
                                "played": 12,
                                "win": 9,
                                "draw": 3,
                                "lose": 0,
                                "goals": {"for": 25, "against": 10},
                            },
                        }
                    ]
                ],
            }
        }
    ]
    assert sync._store_standings(rows, uuid4(), datetime(2026, 11, 20, 12, 0, tzinfo=UTC)) == 0
    assert reset_called is False


def test_has_fresh_standings_snapshot_triggers_pre_kickoff_refresh() -> None:
    now = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)

    class FakeResult:
        def __init__(self, row: Any) -> None:
            self._row = row

        def fetchone(self) -> Any:
            return self._row

    class FakeConnection:
        def __init__(self, acquired: datetime, past_cooldown: bool, needs_refresh: bool) -> None:
            self._acquired = acquired
            self._past_cooldown = past_cooldown
            self._needs_refresh = needs_refresh
            self._calls = 0

        def execute(self, *_args: object) -> FakeResult:
            self._calls += 1
            if self._calls == 1:
                return FakeResult((self._acquired, self._past_cooldown))
            return FakeResult((self._needs_refresh,))

    # Within 30-min cooldown -> stays fresh even if match finished.
    sync_cooldown = ProductSync(
        cast(Any, FakeConnection(now - timedelta(minutes=10), False, True)),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )
    assert sync_cooldown._has_fresh_standings_snapshot(39, 2026) is True

    # Past 30-min cooldown, match finished since capture, upcoming kickoff in <6h -> refresh!
    sync_refresh = ProductSync(
        cast(Any, FakeConnection(now - timedelta(hours=2), True, True)),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )
    assert sync_refresh._has_fresh_standings_snapshot(39, 2026) is False

    # Past 30-min cooldown, no new finished match or no upcoming kickoff -> stays fresh.
    sync_idle = ProductSync(
        cast(Any, FakeConnection(now - timedelta(hours=2), True, False)),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )
    assert sync_idle._has_fresh_standings_snapshot(39, 2026) is True


@contextmanager
def _db_connection() -> Iterator[psycopg.Connection[Any]]:
    dsn = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL / DATABASE_URL not set")
    with psycopg.connect(dsn) as conn:
        # Verify the historical snapshots migration is applied in this database.
        has_table = conn.execute(
            "SELECT to_regclass('football.product_standings_snapshots') IS NOT NULL"
        ).fetchone()
        if not has_table or not has_table[0]:
            pytest.skip("product_standings_snapshots table not migrated in target DB")
        try:
            yield conn
        finally:
            conn.rollback()


def _seed_league_and_teams(
    conn: psycopg.Connection[Any],
    *,
    comp_type: str = "LEAGUE",
    season: int = 2026,
) -> tuple[UUID, UUID, UUID, UUID]:
    comp_id = uuid4()
    season_id = uuid4()
    team_a = uuid4()
    team_b = uuid4()
    conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    conn.execute(
        """INSERT INTO football.seasons (id, competition_id)
           VALUES (%s, %s)""",
        (season_id, comp_id),
    )
    conn.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, country, continent, competition_type,
               season_label, availability_status, source_roles, updated_at
           ) VALUES (%s, %s, 'England', 'Europe', %s, %s,
                     'NO_STANDINGS', '{}'::jsonb, now())""",
        (comp_id, f"Snap Test {comp_id}", comp_type, str(season)),
    )
    for team_id, label in ((team_a, "Team A"), (team_b, "Team B")):
        conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
        conn.execute(
            "INSERT INTO football.product_teams (team_id, name, updated_at) VALUES (%s, %s, now())",
            (team_id, f"{label} {team_id}"),
        )
    return comp_id, season_id, team_a, team_b


def test_persist_standings_snapshot_is_idempotent_and_immutable_in_db() -> None:
    with _db_connection() as conn:
        comp_id, _season_id, team_a, team_b = _seed_league_and_teams(conn)
        captured_at = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        provider_updated = datetime(2026, 11, 20, 11, 45, tzinfo=UTC)
        table = validate_standing_table(
            "",
            "",
            [_row(team_a, 1, updated=provider_updated), _row(team_b, 2)],
            season_label="2026",
        )
        assert table is not None

        snap1 = persist_standings_snapshot(
            conn, comp_id, "2026", table, "api_football", captured_at
        )
        assert snap1 is not None

        # Exact duplicate returns the same snapshot_id.
        snap_dup = persist_standings_snapshot(
            conn, comp_id, "2026", table, "api_football", captured_at
        )
        assert snap_dup == snap1

        # Burst retry within 6h with identical content returns the same snapshot_id.
        snap_burst = persist_standings_snapshot(
            conn,
            comp_id,
            "2026",
            table,
            "api_football",
            captured_at + timedelta(minutes=20),
        )
        assert snap_burst == snap1

        # Capture > 6h later creates a distinct snapshot even if content matches.
        snap_later = persist_standings_snapshot(
            conn,
            comp_id,
            "2026",
            table,
            "api_football",
            captured_at + timedelta(hours=7),
        )
        assert snap_later is not None and snap_later != snap1

        # Immutability trigger blocks updates to COMPLETE snapshots.
        with pytest.raises(RaiseException, match="immutable"), conn.transaction():
            conn.execute(
                "UPDATE football.product_standings_snapshots "
                "SET team_count = 99 WHERE snapshot_id = %s",
                (snap1,),
            )


def test_backfill_standings_from_source_snapshots_in_db(tmp_path: Path) -> None:
    with _db_connection() as conn:
        comp_id, _season_id, team_a, team_b = _seed_league_and_teams(conn)
        conn.execute(
            """INSERT INTO football.providers (id, code, name, source_type)
               VALUES (%s, 'api_football', 'API-Football', 'manual')
               ON CONFLICT (code) DO NOTHING""",
            (uuid4(),),
        )
        prov_row = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'api_football'"
        ).fetchone()
        assert prov_row is not None
        provider_id = prov_row[0]

        ext_comp_id = 990000 + (comp_id.int % 100000)
        ext_team_a = 880000 + (team_a.int % 100000)
        ext_team_b = 770000 + (team_b.int % 100000)
        src_snap_id = uuid4()
        acquired_at = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)
        rel_path = f"raw/standings-{ext_comp_id}-2026.json"
        payload = {
            "response": [
                {
                    "league": {
                        "id": ext_comp_id,
                        "season": 2026,
                        "standings": [
                            [
                                {
                                    "rank": 1,
                                    "team": {"id": ext_team_a},
                                    "points": 12,
                                    "goalsDiff": 5,
                                    "update": "2026-11-18T09:30:00+00:00",
                                    "all": {
                                        "played": 4,
                                        "win": 4,
                                        "draw": 0,
                                        "lose": 0,
                                        "goals": {"for": 8, "against": 3},
                                    },
                                },
                                {
                                    "rank": 2,
                                    "team": {"id": ext_team_b},
                                    "points": 6,
                                    "goalsDiff": -1,
                                    "update": "2026-11-18T09:30:00+00:00",
                                    "all": {
                                        "played": 4,
                                        "win": 2,
                                        "draw": 0,
                                        "lose": 2,
                                        "goals": {"for": 4, "against": 5},
                                    },
                                },
                            ]
                        ],
                    }
                }
            ]
        }
        (tmp_path / "raw").mkdir(parents=True, exist_ok=True)
        (tmp_path / rel_path).write_text(json.dumps(payload), encoding="utf-8")

        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (%s, %s, %s, 'rev-1', %s, %s, repeat('a', 64), 'validated')""",
            (src_snap_id, provider_id, f"standings-{ext_comp_id}-2026", acquired_at, rel_path),
        )
        conn.execute(
            """INSERT INTO football.source_resources (
                   source_snapshot_id, provider_path, sha256, size_bytes, media_type,
                   parse_status, validation_status, acquired_at
               ) VALUES (
                   %s, %s, repeat('b', 64), 100, 'application/json',
                   'parsed', 'valid', %s
               )""",
            (src_snap_id, rel_path, acquired_at),
        )
        conn.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   mapping_method, mapping_confidence,
                   first_seen_at, last_seen_at, source_snapshot_id
               ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
            (comp_id, provider_id, str(ext_comp_id), acquired_at, acquired_at, src_snap_id),
        )
        for tid, ext_tid in ((team_a, ext_team_a), (team_b, ext_team_b)):
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       team_id, provider_id, provider_team_id,
                       mapping_method, mapping_confidence,
                       first_seen_at, last_seen_at, source_snapshot_id
                   ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
                (tid, provider_id, str(ext_tid), acquired_at, acquired_at, src_snap_id),
            )

        summary = backfill_standings_from_source_snapshots(conn, tmp_path)
        assert summary["tables_persisted"] >= 1
        row = conn.execute(
            """SELECT source_kind, team_count, captured_at
               FROM football.product_standings_snapshots
               WHERE source_snapshot_id = %s AND competition_id = %s""",
            (src_snap_id, comp_id),
        ).fetchone()
        assert row == ("PROVIDER_OBSERVED", 2, acquired_at)


def test_reconstruct_historical_standings_snapshot_gate_in_db() -> None:
    from psycopg.errors import InsufficientPrivilege

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        try:
            with conn.transaction():
                admit_provider(conn, "api_football")
        except InsufficientPrivilege:
            pytest.skip("requires superuser/admitted provider in target DB")
        comp_id, season_id, team_a, team_b = _seed_league_and_teams(conn)
        prov_row = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'api_football'"
        ).fetchone()
        assert prov_row is not None
        src_snap_id = uuid4()
        kickoff = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
        cutoff = datetime.now(UTC) + timedelta(days=1)
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (%s, %s, %s, 'rev-1', %s, 'raw/hist.json', repeat('c', 64), 'validated')""",
            (src_snap_id, prov_row[0], f"history-{comp_id}", kickoff),
        )
        fixture_id = uuid4()
        conn.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fixture_id, comp_id, season_id),
        )
        with fixture_attribution(conn, src_snap_id):
            conn.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id,
                       kickoff_at, status, home_score, away_score,
                       result_score_basis, forecast_availability, updated_at, identity_status
                   ) VALUES (
                       %s, %s, %s, %s, %s, 'FINISHED', 2, 0,
                       'REGULATION_90', 'NOT_ENOUGH_HISTORY', %s, 'VERIFIED'
                   )""",
                (fixture_id, comp_id, team_a, team_b, kickoff, kickoff + timedelta(hours=2)),
            )
        conn.execute(
            """INSERT INTO football.product_team_match_history (
                   fixture_id, competition_id, home_team_id, away_team_id,
                   kickoff_at, home_goals, away_goals, source_provider_code,
                   source_snapshot_id
               ) VALUES (%s, %s, %s, %s, %s, 2, 0, 'api_football', %s)""",
            (
                fixture_id,
                comp_id,
                team_a,
                team_b,
                kickoff,
                src_snap_id,
            ),
        )
        conn.execute(
            """INSERT INTO football.product_match_history_decisions (
                   fixture_id, competition_id, home_team_id, away_team_id,
                   kickoff_at, home_goals, away_goals, source_provider_code,
                   source_snapshot_id, source_kickoff_precision, eligible, reason,
                   source_known_at, decided_at
               ) VALUES (
                   %s, %s, %s, %s, %s, 2, 0, 'api_football',
                   %s, 'EXACT', true, 'test_verified', %s, %s
               )""",
            (fixture_id, comp_id, team_a, team_b, kickoff, src_snap_id, kickoff, kickoff),
        )

        # Disabled without explicit opt-in.
        assert (
            reconstruct_historical_standings_snapshot(
                conn, comp_id, season_id, "2026", cutoff, allow_standard_points_rules=False
            )
            is None
        )

        # Enabled when all pre-cutoff fixtures are cleanly finished.
        reconstructed = reconstruct_historical_standings_snapshot(
            conn, comp_id, season_id, "2026", cutoff, allow_standard_points_rules=True
        )
        assert reconstructed is not None
        meta = conn.execute(
            """SELECT source_kind, source_provider_code, team_count
               FROM football.product_standings_snapshots
               WHERE snapshot_id = %s""",
            (reconstructed,),
        ).fetchone()
        assert meta == ("RECONSTRUCTED", "matchforge_results", 2)

        # Add an unresolved pre-cutoff fixture -> reconstruction is refused.
        unresolved_id = uuid4()
        conn.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (unresolved_id, comp_id, season_id),
        )
        with fixture_attribution(conn, src_snap_id):
            conn.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id,
                       kickoff_at, status, forecast_availability, updated_at, identity_status
                   ) VALUES (
                       %s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED'
                   )""",
                (unresolved_id, comp_id, team_b, team_a, kickoff + timedelta(days=2)),
            )
        assert (
            reconstruct_historical_standings_snapshot(
                conn,
                comp_id,
                season_id,
                "2026",
                cutoff + timedelta(days=1),
                allow_standard_points_rules=True,
            )
            is None
        )


def test_backfill_reads_manifest_path_and_resolves_fdo_teams_in_db(tmp_path: Path) -> None:
    from football.product.derived_standings import calculate_standings

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        admit_provider(conn, "api_football")
        admit_provider(conn, "soccerway")
        comp_id, season_id, team_a, team_b = _seed_league_and_teams(conn)
        for code, name in (
            ("api_football", "API-Football"),
            ("football_data_org", "football-data.org"),
        ):
            conn.execute(
                """INSERT INTO football.providers (id, code, name, source_type)
                   VALUES (%s, %s, %s, 'manual')
                   ON CONFLICT (code) DO NOTHING""",
                (uuid4(), code, name),
            )
        fdo_id = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'football_data_org'"
        ).fetchone()
        assert fdo_id is not None
        fdo_provider_id = fdo_id[0]

        src_snap_id = uuid4()
        acquired_at = datetime(2026, 12, 13, 1, 0, tzinfo=UTC)
        manifest_rel = "mvp/football_data_org/2026/12/13/bl1-test.json"
        comp_code = f"TST{comp_id.hex[:6].upper()}"
        team_a_name = conn.execute(
            "SELECT name FROM football.product_teams WHERE team_id = %s", (team_a,)
        ).fetchone()
        team_b_name = conn.execute(
            "SELECT name FROM football.product_teams WHERE team_id = %s", (team_b,)
        ).fetchone()
        assert team_a_name is not None and team_b_name is not None

        (tmp_path / "mvp/football_data_org/2026/12/13").mkdir(parents=True, exist_ok=True)
        payload = {
            "competition": {"code": comp_code},
            "season": {"startDate": "2026-08-28"},
            "standings": [
                {
                    "stage": "REGULAR_SEASON",
                    "type": "TOTAL",
                    "group": None,
                    "table": [
                        {
                            "position": 1,
                            "team": {
                                "id": 991001,
                                "name": f"1. {team_a_name[0]}",
                                "shortName": team_a_name[0],
                            },
                            "playedGames": 10,
                            "won": 8,
                            "draw": 1,
                            "lost": 1,
                            "goalsFor": 22,
                            "goalsAgainst": 8,
                            "goalDifference": 14,
                            "points": 25,
                        },
                        {
                            "position": 2,
                            "team": {
                                "id": 991002,
                                "name": f"FC {team_b_name[0]}",
                                "shortName": team_b_name[0],
                            },
                            "playedGames": 10,
                            "won": 6,
                            "draw": 2,
                            "lost": 2,
                            "goalsFor": 16,
                            "goalsAgainst": 10,
                            "goalDifference": 6,
                            "points": 20,
                        },
                    ],
                }
            ],
        }
        (tmp_path / manifest_rel).write_text(json.dumps(payload), encoding="utf-8")

        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (%s, %s, %s, 'rev-1', %s, %s, repeat('d', 64), 'validated')""",
            (src_snap_id, fdo_provider_id, "standings-78-2026", acquired_at, manifest_rel),
        )
        conn.execute(
            """INSERT INTO football.source_resources (
                   source_snapshot_id, provider_path, sha256, size_bytes, media_type,
                   parse_status, validation_status, acquired_at
               ) VALUES (
                   %s, 'competitions/BL1/standings', repeat('e', 64), 100, 'application/json',
                   'parsed', 'valid', %s
               )""",
            (src_snap_id, acquired_at),
        )
        conn.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   mapping_method, mapping_confidence,
                   first_seen_at, last_seen_at, source_snapshot_id
               ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
            (comp_id, fdo_provider_id, comp_code, acquired_at, acquired_at, src_snap_id),
        )
        # Seed a fixture attributed to api_football so team_a and team_b are canonical participants.
        apif_id = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'api_football'"
        ).fetchone()
        assert apif_id is not None
        apif_snap_id = uuid4()
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (%s, %s, %s, 'rev-1', %s, 'raw/fix.json', repeat('f', 64), 'validated')""",
            (apif_snap_id, apif_id[0], f"fixtures-{comp_id}", acquired_at),
        )
        fix_id = uuid4()
        conn.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fix_id, comp_id, season_id),
        )
        with fixture_attribution(conn, apif_snap_id):
            conn.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id,
                       kickoff_at, status, forecast_availability, updated_at, identity_status
                   ) VALUES (
                       %s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED'
                   )""",
                (fix_id, comp_id, team_a, team_b, acquired_at + timedelta(days=3)),
            )

        summary = backfill_standings_from_source_snapshots(conn, tmp_path, update_latest=True)
        assert summary["missing_files"] == 0
        assert summary["tables_persisted"] >= 1
        assert summary["latest_competitions_updated"] >= 1

        entry_teams = {
            row[0]: row[1]
            for row in conn.execute(
                """SELECT e.position, e.team_id
                   FROM football.product_standings_snapshot_entries e
                   JOIN football.product_standings_snapshots s ON s.snapshot_id = e.snapshot_id
                   WHERE s.source_snapshot_id = %s AND s.competition_id = %s""",
                (src_snap_id, comp_id),
            ).fetchall()
        }
        assert entry_teams == {1: team_a, 2: team_b}

        latest_rows = conn.execute(
            """SELECT team_id, position, source_provider_code
               FROM football.product_standings
               WHERE competition_id = %s
               ORDER BY position""",
            (comp_id,),
        ).fetchall()
        assert latest_rows == [(team_a, 1, "football_data_org"), (team_b, 2, "football_data_org")]

        # Derived calculation must never overwrite real provider standings.
        assert calculate_standings(conn, comp_id, season_id, acquired_at + timedelta(days=1)) == 0
        still_fdo = conn.execute(
            "SELECT DISTINCT source_provider_code "
            "FROM football.product_standings WHERE competition_id = %s",
            (comp_id,),
        ).fetchall()
        assert still_fdo == [("football_data_org",)]


def test_parse_soccerway_standings_feed_league_and_groups() -> None:
    from football.providers.soccerway import parse_standings_feed

    feed = (
        "TZ÷Standings¬TZS÷Overall¬~"
        "TD÷10¬TE÷Group A¬~"
        "TR÷1¬TN÷Arsenal¬TI÷hA1Zm19f¬TM÷6¬TW÷5¬TDR÷1¬TL÷0¬TPF÷10¬TG÷14:4¬TP÷16¬~"
        "TR÷2¬TN÷Chelsea¬TI÷4fGZN2oK¬TM÷6¬TW÷3¬TDR÷2¬TL÷1¬TPF÷4¬TG÷10:6¬TP÷11¬~"
        "TD÷11¬TE÷Group B¬~"
        "TR÷1¬TN÷Liverpool¬TI÷lId4TMwf¬TM÷6¬TW÷4¬TDR÷1¬TL÷1¬TPF÷7¬TG÷12:5¬TP÷13¬~"
        "TR÷2¬TN÷Man City¬TI÷Wtn9Stg0¬TM÷6¬TW÷3¬TDR÷1¬TL÷2¬TPF÷2¬TG÷9:7¬TP÷10¬~"
    )
    tables = parse_standings_feed(feed, stage_name="Group Stage")
    assert len(tables) == 2
    assert tables[0].group_name == "Group A"
    assert tables[0].stage_name == "Group Stage"
    assert [r.position for r in tables[0].rows] == [1, 2]
    assert tables[0].rows[0].provider_team_id == "hA1Zm19f"
    assert tables[0].rows[0].goals_for == 14 and tables[0].rows[0].goals_against == 4
    assert tables[1].group_name == "Group B"
    assert tables[1].rows[1].points == 10


def test_sync_soccerway_standings_in_db() -> None:
    from football.product.soccerway_standings import sync_soccerway_standings
    from football.providers.soccerway import SoccerwayStandingRow, SoccerwayStandingTable

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        admit_provider(conn, "api_football")
        admit_provider(conn, "soccerway")
        comp_id, season_id, team_a, team_b = _seed_league_and_teams(conn)
        for code, name in (
            ("api_football", "API-Football"),
            ("soccerway", "Soccerway"),
        ):
            conn.execute(
                """INSERT INTO football.providers (id, code, name, source_type)
                   VALUES (%s, %s, %s, 'manual')
                   ON CONFLICT (code) DO NOTHING""",
                (uuid4(), code, name),
            )
        apif_id = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'api_football'"
        ).fetchone()
        sw_id = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'soccerway'"
        ).fetchone()
        assert apif_id is not None and sw_id is not None
        now = datetime.now(UTC)
        apif_snap = uuid4()
        sw_snap = uuid4()
        for snap_id, pid, ident in (
            (apif_snap, apif_id[0], f"apif-sw-{comp_id}"),
            (sw_snap, sw_id[0], f"sw-comp-{comp_id}"),
        ):
            conn.execute(
                """INSERT INTO football.source_snapshots (
                       id, provider_id, source_identity, source_revision,
                       acquired_at, manifest_path, manifest_sha256, status
                   ) VALUES (
                       %s, %s, %s, 'rev-1', %s, 'raw/sw.json', repeat('a', 64), 'validated'
                   )""",
                (snap_id, pid, ident, now),
            )
        sw_comp_ext = f"SW{comp_id.hex[:6]}"
        conn.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   mapping_method, mapping_confidence,
                   first_seen_at, last_seen_at, source_snapshot_id
               ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
            (comp_id, sw_id[0], sw_comp_ext, now, now, sw_snap),
        )
        conn.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code, resource_name, last_attempt_at, next_attempt_at
               ) VALUES ('soccerway', %s, %s, 'infinity')""",
            (f"competition-route:{sw_comp_ext}:england/test-league", now),
        )
        team_a_name = conn.execute(
            "SELECT name FROM football.product_teams WHERE team_id = %s", (team_a,)
        ).fetchone()
        team_b_name = conn.execute(
            "SELECT name FROM football.product_teams WHERE team_id = %s", (team_b,)
        ).fetchone()
        assert team_a_name is not None and team_b_name is not None
        fix_id = uuid4()
        conn.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fix_id, comp_id, season_id),
        )
        with fixture_attribution(conn, apif_snap):
            conn.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id,
                       kickoff_at, status, forecast_availability, updated_at, identity_status
                   ) VALUES (
                       %s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED'
                   )""",
                (fix_id, comp_id, team_a, team_b, now + timedelta(days=2)),
            )

        class StubSoccerwayClient:
            def standings(self, route: str) -> list[SoccerwayStandingTable]:
                assert route == "england/test-league"
                return [
                    SoccerwayStandingTable(
                        stage_name="Main",
                        group_name="",
                        rows=(
                            SoccerwayStandingRow(
                                1, "swTeam1", team_a_name[0], 10, 8, 1, 1, 20, 6, 14, 25
                            ),
                            SoccerwayStandingRow(
                                2, "swTeam2", team_b_name[0], 10, 6, 2, 2, 15, 9, 6, 20
                            ),
                        ),
                        fetched_at=now,
                    )
                ]

        summary = sync_soccerway_standings(
            conn,
            cast(Any, StubSoccerwayClient()),
            competition=str(comp_id),
            limit=5,
            force=True,
        )
        assert summary["competitions_updated"] == 1
        assert summary["tables_persisted"] == 1
        assert summary["latest_updated"] == 1
        snap_row = conn.execute(
            """SELECT source_provider_code, source_kind, team_count
               FROM football.product_standings_snapshots
               WHERE competition_id = %s""",
            (comp_id,),
        ).fetchone()
        assert snap_row == ("soccerway", "PROVIDER_OBSERVED", 2)


def _seed_resilience_competitions(
    conn: Any, sw_id: UUID, sw_snap: UUID, now: datetime
) -> tuple[list[tuple[UUID, str, UUID, UUID, str]], dict[UUID, str]]:
    comps: list[tuple[UUID, str, UUID, UUID, str]] = []
    for cname, country, continent, ctype, route in (
        ("GFA League", "Gambia", "Africa", "UNKNOWN", "gambia/gfa-league"),
        ("Asian Cup", "Asia", "Asia", "CUP", "asia/asian-cup"),
        ("Lower League", "Poland", "Europe", "LEAGUE", "poland/lower-league"),
    ):
        cid, _sid, ta, tb = _seed_league_and_teams(conn)
        conn.execute(
            """UPDATE football.product_competitions
               SET name = %s, country = %s, continent = %s, competition_type = %s
               WHERE competition_id = %s""",
            (cname, country, continent, ctype, cid),
        )
        ext_id = f"SW{cid.hex[:6]}"
        conn.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   mapping_method, mapping_confidence,
                   first_seen_at, last_seen_at, source_snapshot_id
               ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
            (cid, sw_id, ext_id, now, now, sw_snap),
        )
        conn.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code, resource_name, last_attempt_at, next_attempt_at
               ) VALUES ('soccerway', %s, %s, 'infinity')""",
            (f"competition-route:{ext_id}:{route}", now),
        )
        fix_id = uuid4()
        conn.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fix_id, cid, _sid),
        )
        with fixture_attribution(conn, sw_snap):
            conn.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id,
                       kickoff_at, status, forecast_availability, updated_at, identity_status
                   ) VALUES (
                       %s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED'
                   )""",
                (fix_id, cid, ta, tb, now + timedelta(days=2)),
            )
        comps.append((cid, route, ta, tb, cname))
    names_by_team: dict[UUID, str] = {}
    for _cid, _route, ta, tb, _cname in comps:
        for tid in (ta, tb):
            r = conn.execute(
                "SELECT name FROM football.product_teams WHERE team_id = %s", (tid,)
            ).fetchone()
            assert r is not None
            names_by_team[tid] = str(r[0])
    return comps, names_by_team


def test_soccerway_standings_integrity_resilience_and_coverage() -> None:
    from football.product.soccerway_standings import (
        standings_coverage_report,
        sync_soccerway_standings,
    )
    from football.providers.base import ProviderFetchError
    from football.providers.soccerway import SoccerwayStandingRow, SoccerwayStandingTable

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        admit_provider(conn, "api_football")
        admit_provider(conn, "soccerway")
        for code, name in (("api_football", "API-Football"), ("soccerway", "Soccerway")):
            conn.execute(
                """INSERT INTO football.providers (id, code, name, source_type)
                   VALUES (%s, %s, %s, 'manual')
                   ON CONFLICT (code) DO NOTHING""",
                (uuid4(), code, name),
            )
        sw_row = conn.execute(
            "SELECT id FROM football.providers WHERE code = 'soccerway'"
        ).fetchone()
        assert sw_row is not None
        sw_id = sw_row[0]
        now = datetime.now(UTC)
        sw_snap = uuid4()
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (
                   %s, %s, %s, 'rev-1', %s, 'raw/sw-int.json', repeat('a', 64), 'validated'
               )""",
            (sw_snap, sw_id, f"sw-int-{uuid4()}", now),
        )

        comps, names_by_team = _seed_resilience_competitions(conn, sw_id, sw_snap, now)
        mode = {"phase": "initial"}

        class ResilienceStubClient:
            def standings(self, route: str) -> list[SoccerwayStandingTable]:
                if route == "asia/asian-cup":
                    raise ProviderFetchError("HTTP Error 404: Not Found")
                if route == "poland/lower-league" and mode["phase"] == "outage":
                    raise ProviderFetchError("network timeout")
                if route == "gambia/gfa-league" and mode["phase"] == "incomplete":
                    _, _, ta, _tb, _ = comps[0]
                    row = SoccerwayStandingRow(
                        1, "t1", names_by_team[ta], 5, 5, 0, 0, 10, 0, 10, 15
                    )
                    return [
                        SoccerwayStandingTable(
                            "Main", "", (row,), fetched_at=now + timedelta(hours=7)
                        )
                    ]
                for _cid, c_route, ta, tb, _cname in comps:
                    if c_route == route:
                        r1 = SoccerwayStandingRow(
                            1, "t1", names_by_team[ta], 5, 4, 1, 0, 9, 2, 7, 13
                        )
                        r2 = SoccerwayStandingRow(
                            2, "t2", names_by_team[tb], 5, 2, 1, 2, 5, 6, -1, 7
                        )
                        return [SoccerwayStandingTable("Main", "", (r1, r2), fetched_at=now)]
                return []

        client = cast(Any, ResilienceStubClient())
        # Phase 1: Initial global sweep covers UNKNOWN + LEAGUE; CUP is NO_STANDINGS_EXPECTED.
        s1 = sync_soccerway_standings(conn, client, limit=None, force=False)
        assert s1["competitions_updated"] >= 2
        assert s1["no_standings_expected"] >= 1
        assert s1["transient_failures"] == 0

        # Phase 2: Repeated run without force skips due-later competitions (idempotent).
        s2 = sync_soccerway_standings(conn, client, limit=None, force=False)
        assert s2["competitions_attempted"] == 0

        # Phase 3: Outage on poland/lower-league preserves last-known-good & continues to gambia.
        mode["phase"] = "outage"
        s3 = sync_soccerway_standings(conn, client, limit=None, force=True)
        assert s3["transient_failures"] >= 1
        poland_rows = conn.execute(
            "SELECT COUNT(*) FROM football.product_standings WHERE competition_id = %s",
            (comps[2][0],),
        ).fetchone()
        assert poland_rows == (2,)

        # Phase 4: Incomplete response on gambia/gfa-league preserves last-known-good standings.
        mode["phase"] = "incomplete"
        s4 = sync_soccerway_standings(
            conn, client, competition=str(comps[0][0]), limit=5, force=True
        )
        assert s4["incomplete_or_unmapped"] == 1
        gambia_rows = conn.execute(
            "SELECT COUNT(*) FROM football.product_standings WHERE competition_id = %s",
            (comps[0][0],),
        ).fetchone()
        assert gambia_rows == (2,)

        report = standings_coverage_report(conn)
        assert report["total_mapped_competitions"] >= 3
        assert report["with_observed_snapshot"] >= 2
        assert (
            report["no_standings_feed"]
            + report.get("status_breakdown", {}).get("NOT_APPLICABLE", 0)
            >= 1
        )
        assert "Africa" in report["by_continent"]
        assert "fixture_coverage" in report
        assert "failing_competitions" in report


def test_soccerway_parser_tc_conferences_and_duplicate_handling() -> None:
    from football.providers.soccerway import parse_standings_feed

    feed = (
        "TB÷246¬TC÷Western Conference¬~"
        "TR÷1¬TI÷w1¬TN÷Vancouver Whitecaps¬TM÷10¬TW÷7¬TDR÷2¬TL÷1¬TG÷20:8¬TP÷23¬~"
        "TR÷1¬TI÷w1¬TN÷Vancouver Whitecaps¬TM÷10¬TW÷7¬TDR÷2¬TL÷1¬TG÷20:8¬TP÷23¬~"
        "TR÷2¬TI÷w2¬TN÷Seattle Sounders¬TM÷10¬TW÷5¬TDR÷3¬TL÷2¬TG÷15:10¬TP÷18¬~"
        "TB÷247¬TC÷Eastern Conference¬~"
        "TR÷1¬TI÷e1¬TN÷Nashville SC¬TM÷10¬TW÷8¬TDR÷1¬TL÷1¬TG÷22:7¬TP÷25¬~"
        "TR÷2¬TI÷e2¬TN÷Inter Miami¬TM÷10¬TW÷6¬TDR÷2¬TL÷2¬TG÷19:11¬TP÷20¬~"
    )
    tables = parse_standings_feed(feed, stage_name="Main")
    assert len(tables) == 2
    assert tables[0].group_name == "Western Conference"
    assert len(tables[0].rows) == 2  # exact duplicate row deduplicated
    assert tables[1].group_name == "Eastern Conference"
    assert len(tables[1].rows) == 2

    # Conflicting duplicate row for same provider_team_id is preserved so validation catches it.
    conflict_feed = (
        "TE÷Group A¬~"
        "TR÷1¬TI÷t1¬TN÷Club A¬TM÷5¬TW÷4¬TDR÷1¬TL÷0¬TG÷10:2¬TP÷13¬~"
        "TR÷2¬TI÷t1¬TN÷Club A¬TM÷5¬TW÷3¬TDR÷1¬TL÷1¬TG÷8:4¬TP÷10¬~"
    )
    conflict_tables = parse_standings_feed(conflict_feed, stage_name="Main")
    assert len(conflict_tables) == 1
    assert len(conflict_tables[0].rows) == 2


def test_validate_standing_table_allows_negative_points() -> None:
    t1, t2 = uuid4(), uuid4()
    table = validate_standing_table(
        "",
        "",
        [
            _row(t1, 1, played=5, won=3, drawn=1, lost=1, gf=8, ga=4, gd=4, points=10),
            _row(t2, 2, played=5, won=0, drawn=0, lost=5, gf=1, ga=12, gd=-11, points=-12),
        ],
        season_label="2026",
    )
    assert table is not None
    assert table.rows[1].points == -12

    invalid_goals = validate_standing_table(
        "",
        "",
        [
            _row(t1, 1, played=5, won=3, drawn=1, lost=1, gf=-1, ga=4, gd=-5, points=10),
            _row(t2, 2, played=5, won=1, drawn=0, lost=4, gf=2, ga=8, gd=-6, points=3),
        ],
        season_label="2026",
    )
    assert invalid_goals is None


def test_competition_team_index_verified_priority_and_no_collision() -> None:
    from football.product.standings_snapshots import CompetitionTeamIndex

    verified_team = uuid4()
    provisional_dup = uuid4()
    alianza_sv = uuid4()
    alianza_pa = uuid4()

    idx = CompetitionTeamIndex(
        participant_ids=frozenset({verified_team, provisional_dup, alianza_sv, alianza_pa}),
        active_ids=frozenset({verified_team, provisional_dup, alianza_sv, alianza_pa}),
        active_by_name={
            "fulham": {verified_team, provisional_dup},
            "alianza": {alianza_pa},
            "alianza fc": {alianza_sv},
        },
        all_by_name={
            "fulham": {verified_team, provisional_dup},
            "alianza": {alianza_pa},
            "alianza fc": {alianza_sv},
        },
        active_by_stripped={
            "fulham": {verified_team, provisional_dup},
            "alianza": {alianza_pa, alianza_sv},
        },
        all_by_stripped={
            "fulham": {verified_team, provisional_dup},
            "alianza": {alianza_pa, alianza_sv},
        },
        verified_ids=frozenset({verified_team, alianza_sv, alianza_pa}),
        verified_by_name={"fulham": {verified_team}},
        verified_by_stripped={"fulham": {verified_team}},
    )

    # Unmapped Fulham resolves uniquely to verified_team despite provisional dup in active_by_name.
    assert idx.resolve(None, ("Fulham",)) == verified_team
    # Mapped verified teams never get shadowed by stripped-name collisions.
    assert idx.resolve(alianza_sv, ("Alianza FC",)) == alianza_sv
    assert idx.resolve(alianza_pa, ("Alianza",)) == alianza_pa
    # Excluded ID prevents two rows from claiming the same canonical team.
    assert (
        idx.resolve(None, ("Fulham",), exclude_ids=frozenset({verified_team, provisional_dup}))
        is None
    )

    # Tie-breaker resolves dominant verified participant (>= 3x fixtures) but rejects equal counts.
    dominant, minor, eq_a, eq_b = uuid4(), uuid4(), uuid4(), uuid4()
    tie_idx = CompetitionTeamIndex(
        participant_ids=frozenset({dominant, minor, eq_a, eq_b}),
        active_ids=frozenset({dominant, minor, eq_a, eq_b}),
        active_by_name={},
        all_by_name={},
        active_by_stripped={},
        all_by_stripped={},
        verified_ids=frozenset({dominant, minor, eq_a, eq_b}),
        verified_by_name={"leeds": {dominant, minor}, "equal fc": {eq_a, eq_b}},
        verified_fixture_counts={dominant: 32, minor: 1, eq_a: 5, eq_b: 5},
    )
    assert tie_idx.resolve(None, ("Leeds",)) == dominant
    assert tie_idx.resolve(None, ("Equal FC",)) is None


def test_multi_stage_and_league_phase_groups_persist_without_upsert_conflict() -> None:
    from football.product.soccerway_standings import (
        standings_coverage_report,
        sync_soccerway_standings,
    )
    from football.providers.soccerway import SoccerwayStandingRow, SoccerwayStandingTable

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        now = datetime.now(UTC)
        sw_id = admit_provider(conn, "soccerway")
        sw_snap = uuid4()
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (
                   %s, %s, %s, 'rev-1', %s, 'raw/sw-multi.json', repeat('a', 64), 'validated'
               )""",
            (sw_snap, sw_id, f"sw-multi-{uuid4()}", now),
        )
        comp_id, t1, t2 = uuid4(), uuid4(), uuid4()
        conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
        conn.execute(
            """INSERT INTO football.product_competitions (
                   competition_id, name, country, continent, division, competition_type,
                   season_label, fixtures_available, results_available, standings_available,
                   h2h_available, forecast_available, xg_available, team_stats_available,
                   availability_status, source_roles, updated_at
               ) VALUES (
                   %s, 'Multi Stage Cup', 'Colombia', 'South America', 1, 'LEAGUE', '2026',
                   true, true, true, false, false, false, false,
                   'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
               )""",
            (comp_id, now),
        )
        ext_comp_id = f"sw-multi-{uuid4()}"
        conn.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   mapping_method, mapping_confidence,
                   source_snapshot_id, first_seen_at, last_seen_at
               ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
            (comp_id, sw_id, ext_comp_id, sw_snap, now, now),
        )
        conn.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code, resource_name, last_attempt_at, next_attempt_at
               ) VALUES (
                   'soccerway', %s, %s, %s
               )""",
            (f"competition-route:{ext_comp_id}:colombia/primera-b", now, now),
        )
        p1_id, p2_id = f"p1-{uuid4()}", f"p2-{uuid4()}"
        for tid, pid, name in ((t1, p1_id, "Team One"), (t2, p2_id, "Team Two")):
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (tid,))
            conn.execute(
                """INSERT INTO football.product_teams (team_id, name, country, updated_at)
                   VALUES (%s, %s, 'Colombia', %s)""",
                (tid, name, now),
            )
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       team_id, provider_id, provider_team_id,
                       mapping_method, mapping_confidence,
                       source_snapshot_id, first_seen_at, last_seen_at
                   ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
                (tid, sw_id, pid, sw_snap, now, now),
            )
        conn.commit()

        class MultiStageStubClient:
            def standings(self, _route: str) -> list[SoccerwayStandingTable]:
                r1 = SoccerwayStandingRow(1, p1_id, "Team One", 5, 4, 1, 0, 9, 2, 7, 13)
                r2 = SoccerwayStandingRow(2, p2_id, "Team Two", 5, 1, 1, 3, 2, 9, -7, 4)
                syn = SoccerwayStandingRow(1, p2_id, "Team Two", 5, 1, 1, 3, 2, 9, -7, 4)
                return [
                    SoccerwayStandingTable("Apertura", "Group A", (r1, r2), fetched_at=now),
                    SoccerwayStandingTable("Clausura", "Group A", (r2, r1), fetched_at=now),
                    SoccerwayStandingTable(
                        "Clausura", "Ranking of second-placed teams", (syn,), fetched_at=now
                    ),
                ]

        summary = sync_soccerway_standings(
            conn, cast(Any, MultiStageStubClient()), competition=str(comp_id), limit=5, force=True
        )
        assert summary["competitions_updated"] == 1
        assert summary["tables_persisted"] == 2
        assert summary["synthetic_tables_skipped"] == 1
        assert summary["persistence_error"] == 0
        snaps = conn.execute(
            """SELECT stage, group_name
               FROM football.product_standings_snapshots
               WHERE competition_id = %s
               ORDER BY stage""",
            (comp_id,),
        ).fetchall()
        assert snaps == [("APERTURA", "group a"), ("CLAUSURA", "group a")]
        ps_rows = conn.execute(
            "SELECT COUNT(*) FROM football.product_standings WHERE competition_id = %s",
            (comp_id,),
        ).fetchone()
        assert ps_rows == (2,)
        rep = standings_coverage_report(conn)
        assert rep["with_observed_snapshot"] == 1
        assert "team_coverage" in rep
        assert "unresolved_team_identity_with_snapshot" in rep["fixture_coverage"]


def test_alias_aware_standings_resolution_scopes_and_categories() -> None:
    from datetime import timedelta

    from football.identity.names import team_category
    from football.identity.resolver import IdentityResolver
    from football.product.fixture_attribution import fixture_attribution
    from football.product.standings_snapshots import (
        CompetitionTeamIndex,
        load_competition_team_index,
    )

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        now = datetime.now(UTC)
        sw_id = admit_provider(conn, "soccerway")
        sw_snap = uuid4()
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (
                   %s, %s, %s, 'rev-1', %s, 'raw/sw-alias.json', repeat('c', 64), 'validated'
               )""",
            (sw_snap, sw_id, f"sw-alias-{uuid4()}", now),
        )
        comp_a, comp_b = uuid4(), uuid4()
        season_a = uuid4()
        t_roma, t_east_bengal, t_east_bengal_ii, t_other_country, t_ambig_1, t_ambig_2 = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        for cid, name, country in (
            (comp_a, "Indian Super League", "India"),
            (comp_b, "Serie A", "Italy"),
        ):
            conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (cid,))
            conn.execute(
                """INSERT INTO football.product_competitions (
                       competition_id, name, country, continent, division, competition_type,
                       season_label, fixtures_available, results_available, standings_available,
                       h2h_available, forecast_available, xg_available, team_stats_available,
                       availability_status, source_roles, updated_at
                   ) VALUES (
                       %s, %s, %s, 'Asia', 1, 'LEAGUE', '2026',
                       true, true, true, false, false, false, false,
                       'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
                   )""",
                (cid, name, country, now),
            )
        conn.execute(
            "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
            (season_a, comp_a),
        )
        for tid, name, country in (
            (t_east_bengal, "East Bengal", "India"),
            (t_east_bengal_ii, "East Bengal II", "India"),
            (t_roma, "AS Roma", "Italy"),
            (t_other_country, "Deportivo La Coruña", "Spain"),
            (t_ambig_1, "Alianza Lima", "India"),
            (t_ambig_2, "Alianza Atletico", "India"),
        ):
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (tid,))
            conn.execute(
                """INSERT INTO football.product_teams (team_id, name, country, updated_at)
                   VALUES (%s, %s, %s, %s)""",
                (tid, name, country, now),
            )
        # Verified fixture in comp_a for East Bengal and East Bengal II + ambiguous pair
        for idx, (home, away) in enumerate(
            ((t_east_bengal, t_ambig_1), (t_east_bengal_ii, t_ambig_2))
        ):
            fid = uuid4()
            conn.execute(
                "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
                (fid, comp_a, season_a),
            )
            with fixture_attribution(conn, sw_snap):
                conn.execute(
                    """INSERT INTO football.product_fixtures (
                           fixture_id, competition_id, home_team_id, away_team_id,
                           kickoff_at, status, identity_status, forecast_availability, updated_at
                       ) VALUES (
                           %s, %s, %s, %s, %s, 'SCHEDULED', 'VERIFIED', 'NOT_ENOUGH_HISTORY', %s
                       )""",
                    (fid, comp_a, home, away, now + timedelta(days=idx + 1), now),
                )

        # Insert scoped canonical_team_aliases
        conn.execute(
            """INSERT INTO football.canonical_team_aliases (
                   team_id, alias_name, normalized_name, alias_kind,
                   provider_code, country, competition_id,
                   confidence, provenance, recorded_by, active, valid_to
               ) VALUES
               (%s, 'Emami East Bengal', 'emami east bengal', 'SPONSOR_NAME',
                'soccerway', 'India', %s, 'CONFIRMED', 'test', 'test', true, NULL),
               (%s, 'East Bengal Reserves', 'east bengal reserves', 'ABBREVIATION',
                NULL, 'India', %s, 'CONFIRMED', 'test', 'test', true, NULL),
               (%s, 'Retired Bengal', 'retired bengal', 'HISTORICAL_NAME',
                NULL, 'India', %s, 'CONFIRMED', 'test', 'test', true, %s),
               (%s, 'Inactive Bengal', 'inactive bengal', 'HISTORICAL_NAME',
                NULL, 'India', %s, 'CONFIRMED', 'test', 'test', false, NULL),
               (%s, 'Alianza', 'alianza', 'ABBREVIATION',
                NULL, 'India', %s, 'CONFIRMED', 'test', 'test', true, NULL),
               (%s, 'Alianza', 'alianza', 'ABBREVIATION',
                NULL, 'India', %s, 'CONFIRMED', 'test', 'test', true, NULL),
               (%s, 'Roma', 'roma', 'ABBREVIATION',
                NULL, 'Italy', NULL, 'CONFIRMED', 'test', 'test', true, NULL),
               (%s, 'Deportivo La Coruna', 'deportivo la coruna', 'TRANSLITERATION',
                NULL, 'Spain', NULL, 'CONFIRMED', 'test', 'test', true, NULL)
            """,
            (
                t_east_bengal,
                comp_a,
                t_east_bengal_ii,
                comp_a,
                t_east_bengal,
                comp_a,
                (now - timedelta(days=5)).date(),
                t_east_bengal,
                comp_a,
                t_ambig_1,
                comp_a,
                t_ambig_2,
                comp_a,
                t_roma,
                t_other_country,
            ),
        )
        conn.commit()

        resolver = IdentityResolver(conn)
        # Competition + provider scoping
        aliases_sw = resolver.canonical_team_aliases(
            (t_east_bengal,), country="India", competition_id=comp_a, provider_code="soccerway"
        )
        assert "emami east bengal" in aliases_sw[t_east_bengal]
        assert "retired bengal" not in aliases_sw[t_east_bengal]
        assert "inactive bengal" not in aliases_sw[t_east_bengal]

        # Wrong provider and wrong competition must not see provider/competition-scoped alias
        aliases_other_prov = resolver.canonical_team_aliases(
            (t_east_bengal,), country="India", competition_id=comp_a, provider_code="api_football"
        )
        assert "emami east bengal" not in aliases_other_prov[t_east_bengal]
        aliases_wrong_comp = resolver.canonical_team_aliases(
            (t_east_bengal,), country="India", competition_id=comp_b, provider_code="soccerway"
        )
        assert "emami east bengal" not in aliases_wrong_comp[t_east_bengal]

        # Country-scoped aliases respect country
        roma_it = resolver.canonical_team_aliases((t_roma,), country="Italy")
        roma_es = resolver.canonical_team_aliases((t_roma,), country="Spain")
        assert "roma" in roma_it[t_roma]
        assert "roma" not in roma_es[t_roma]

        # CompetitionTeamIndex resolves verified alias, rejects ambiguous alias & cross-category
        idx = load_competition_team_index(conn, comp_a, provider_code="soccerway")
        assert idx.resolve(None, ("Emami East Bengal",)) == t_east_bengal
        assert idx.resolve(None, ("Alianza",)) is None  # ambiguous across t_ambig_1 and t_ambig_2

        # Senior vs reserve/women category guard
        cat_idx = CompetitionTeamIndex(
            participant_ids=frozenset({t_east_bengal, t_east_bengal_ii}),
            active_ids=frozenset({t_east_bengal, t_east_bengal_ii}),
            active_by_name={"east bengal": {t_east_bengal}, "east bengal ii": {t_east_bengal_ii}},
            all_by_name={"east bengal": {t_east_bengal}, "east bengal ii": {t_east_bengal_ii}},
            active_by_stripped={
                "east bengal": {t_east_bengal},
                "east bengal ii": {t_east_bengal_ii},
            },
            all_by_stripped={
                "east bengal": {t_east_bengal},
                "east bengal ii": {t_east_bengal_ii},
            },
            team_categories={
                t_east_bengal: team_category("East Bengal"),
                t_east_bengal_ii: team_category("East Bengal II"),
            },
        )
        assert cat_idx.resolve(None, ("East Bengal",)) == t_east_bengal
        assert cat_idx.resolve(None, ("East Bengal II",)) == t_east_bengal_ii
        assert cat_idx.resolve(None, ("East Bengal W",)) is None


def test_partial_group_failure_surfaces_error_while_retaining_valid_group() -> None:
    from football.product.soccerway_standings import sync_soccerway_standings
    from football.providers.soccerway import SoccerwayStandingRow, SoccerwayStandingTable

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        now = datetime.now(UTC)
        sw_id = admit_provider(conn, "soccerway")
        sw_snap = uuid4()
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (
                   %s, %s, %s, 'rev-1', %s, 'raw/sw-libya.json', repeat('b', 64), 'validated'
               )""",
            (sw_snap, sw_id, f"sw-libya-{uuid4()}", now),
        )
        comp_id, t1, t2, t3 = uuid4(), uuid4(), uuid4(), uuid4()
        conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
        conn.execute(
            """INSERT INTO football.product_competitions (
                   competition_id, name, country, continent, division, competition_type,
                   season_label, fixtures_available, results_available, standings_available,
                   h2h_available, forecast_available, xg_available, team_stats_available,
                   availability_status, source_roles, updated_at
               ) VALUES (
                   %s, 'Libya Test League', 'Libya', 'Africa', 1, 'LEAGUE', '2026',
                   true, true, true, false, false, false, false,
                   'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
               )""",
            (comp_id, now),
        )
        ext_comp_id = f"sw-libya-{uuid4()}"
        conn.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   mapping_method, mapping_confidence,
                   source_snapshot_id, first_seen_at, last_seen_at
               ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
            (comp_id, sw_id, ext_comp_id, sw_snap, now, now),
        )
        conn.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code, resource_name, last_attempt_at, next_attempt_at
               ) VALUES ('soccerway', %s, %s, %s)""",
            (f"competition-route:{ext_comp_id}:libya/premier-league", now, now),
        )
        pids = [f"p-{i}-{uuid4()}" for i in range(3)]
        for tid, pid, name in (
            (t1, pids[0], "Libya A"),
            (t2, pids[1], "Libya B"),
            (t3, pids[2], "Libya C"),
        ):
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (tid,))
            conn.execute(
                """INSERT INTO football.product_teams (team_id, name, country, updated_at)
                   VALUES (%s, %s, 'Libya', %s)""",
                (tid, name, now),
            )
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       team_id, provider_id, provider_team_id,
                       mapping_method, mapping_confidence,
                       source_snapshot_id, first_seen_at, last_seen_at
                   ) VALUES (%s, %s, %s, 'explicit_crosswalk', 1.0, %s, %s, %s)""",
                (tid, sw_id, pid, sw_snap, now, now),
            )
        conn.commit()

        class PartialGroupClient:
            def standings(self, _route: str) -> list[SoccerwayStandingTable]:
                g1_ok = SoccerwayStandingRow(1, pids[2], "Libya C", 5, 3, 1, 1, 8, 4, 4, 10)
                g1_missing = SoccerwayStandingRow(
                    2, "unmapped-ghar", "Shabab Al Ghar", 5, 1, 1, 3, 4, 8, -4, 4
                )
                g2_a = SoccerwayStandingRow(1, pids[0], "Libya A", 5, 4, 1, 0, 10, 2, 8, 13)
                g2_b = SoccerwayStandingRow(2, pids[1], "Libya B", 5, 2, 1, 2, 6, 6, 0, 7)
                return [
                    SoccerwayStandingTable("Main", "Group 1", (g1_ok, g1_missing), fetched_at=now),
                    SoccerwayStandingTable("Main", "Group 2", (g2_a, g2_b), fetched_at=now),
                ]

        summary = sync_soccerway_standings(
            conn, cast(Any, PartialGroupClient()), competition=str(comp_id), limit=5, force=True
        )
        assert summary["tables_persisted"] == 1
        assert summary["tables_skipped"] == 1
        assert summary["unmapped_team"] == 1
        state = conn.execute(
            """SELECT last_error FROM football.product_provider_refresh_state
               WHERE provider_code = 'soccerway' AND resource_name = %s""",
            (f"standings-sync:{comp_id}",),
        ).fetchone()
        assert state is not None and state[0] is not None
        assert state[0].startswith("UNMAPPED_TEAM:")

        # Repeated sync is idempotent and does not duplicate Group 2 snapshot.
        sync_soccerway_standings(
            conn, cast(Any, PartialGroupClient()), competition=str(comp_id), limit=5, force=True
        )
        snap_count = conn.execute(
            "SELECT COUNT(*) FROM football.product_standings_snapshots WHERE competition_id = %s",
            (comp_id,),
        ).fetchone()
        assert snap_count == (1,)


def test_dotted_club_affixes_strip_cleanly_while_preserving_categories() -> None:
    from football.identity.names import normalize_team_name, team_category
    from football.product.standings_snapshots import CompetitionTeamIndex, _strip_club_affixes

    assert _strip_club_affixes(normalize_team_name("Aurora F.C.")) == "aurora"
    assert _strip_club_affixes(normalize_team_name("Club Deportivo S.C.")) == "deportivo"

    aurora_id, eb_senior, eb_res = uuid4(), uuid4(), uuid4()
    idx = CompetitionTeamIndex(
        participant_ids=frozenset({aurora_id, eb_senior, eb_res}),
        active_ids=frozenset({aurora_id, eb_senior, eb_res}),
        active_by_name={"aurora": {aurora_id}, "east bengal": {eb_senior}},
        all_by_name={
            "aurora": {aurora_id},
            "east bengal": {eb_senior},
            "east bengal ii": {eb_res},
        },
        active_by_stripped={"aurora": {aurora_id}, "east bengal": {eb_senior}},
        all_by_stripped={
            "aurora": {aurora_id},
            "east bengal": {eb_senior},
            "east bengal ii": {eb_res},
        },
        team_categories={
            aurora_id: team_category("Aurora"),
            eb_senior: team_category("East Bengal"),
            eb_res: team_category("East Bengal II"),
        },
    )
    assert idx.resolve(None, ("Aurora F.C.",)) == aurora_id
    assert idx.resolve(None, ("East Bengal FC",)) == eb_senior
    assert idx.resolve(None, ("East Bengal II",)) == eb_res
    for reserve_label in (
        "East Bengal 2",
        "East Bengal B",
        "East Bengal Club II",
        "East Bengal Reserves",
        "East Bengal FC Reserve Team",
        "East Bengal W",
    ):
        assert idx.resolve(None, (reserve_label,)) != eb_senior


def test_contextual_east_bengal_alias_resolution_cfl_vs_isl() -> None:
    from datetime import timedelta

    from football.identity.resolver import IdentityResolver
    from football.product.fixture_attribution import fixture_attribution
    from football.product.standings_snapshots import load_competition_team_index

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        now = datetime.now(UTC)
        sw_id = admit_provider(conn, "soccerway")
        sw_snap = uuid4()
        conn.execute(
            """INSERT INTO football.source_snapshots (
                   id, provider_id, source_identity, source_revision,
                   acquired_at, manifest_path, manifest_sha256, status
               ) VALUES (
                   %s, %s, %s, 'rev-1', %s, 'raw/sw-eb.json', repeat('d', 64), 'validated'
               )""",
            (sw_snap, sw_id, f"sw-eb-{uuid4()}", now),
        )
        cfl_id, isl_id = uuid4(), uuid4()
        cfl_season, isl_season = uuid4(), uuid4()
        eb_senior, eb_reserve, opp_cfl, opp_isl = uuid4(), uuid4(), uuid4(), uuid4()

        for cid, name in ((cfl_id, "Calcutta Football League"), (isl_id, "Indian Super League")):
            conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (cid,))
            conn.execute(
                """INSERT INTO football.product_competitions (
                       competition_id, name, country, continent, division, competition_type,
                       season_label, fixtures_available, results_available, standings_available,
                       h2h_available, forecast_available, xg_available, team_stats_available,
                       availability_status, source_roles, updated_at
                   ) VALUES (
                       %s, %s, 'India', 'Asia', 1, 'LEAGUE', '2026',
                       true, true, true, false, false, false, false,
                       'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
                   )""",
                (cid, name, now),
            )
        conn.execute(
            "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s), (%s, %s)",
            (cfl_season, cfl_id, isl_season, isl_id),
        )
        for tid, name in (
            (eb_senior, "East Bengal"),
            (eb_reserve, "East Bengal II"),
            (opp_cfl, "Kidderpore SC"),
            (opp_isl, "Mohun Bagan"),
        ):
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (tid,))
            conn.execute(
                """INSERT INTO football.product_teams (team_id, name, country, updated_at)
                   VALUES (%s, %s, 'India', %s)""",
                (tid, name, now),
            )
        for cid, sid, home, away in (
            (cfl_id, cfl_season, eb_reserve, opp_cfl),
            (isl_id, isl_season, eb_senior, opp_isl),
        ):
            fid = uuid4()
            conn.execute(
                "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
                (fid, cid, sid),
            )
            with fixture_attribution(conn, sw_snap):
                conn.execute(
                    """INSERT INTO football.product_fixtures (
                           fixture_id, competition_id, home_team_id, away_team_id,
                           kickoff_at, status, identity_status, forecast_availability, updated_at
                       ) VALUES (
                           %s, %s, %s, %s, %s, 'SCHEDULED', 'VERIFIED', 'NOT_ENOUGH_HISTORY', %s
                       )""",
                    (fid, cid, home, away, now + timedelta(days=1), now),
                )

        conn.execute(
            """INSERT INTO football.canonical_team_aliases (
                   team_id, alias_name, normalized_name, alias_kind,
                   country, competition_id, team_category,
                   confidence, provenance, recorded_by, active
               ) VALUES
               (%s, 'East Bengal Club II', 'east bengal club ii', 'ABBREVIATION',
                'India', %s, 'RESERVE', 'CONFIRMED', 'test', 'test', true),
               (%s, 'East Bengal Reserves', 'east bengal reserves', 'ABBREVIATION',
                'India', %s, 'RESERVE', 'CONFIRMED', 'test', 'test', true)""",
            (eb_reserve, cfl_id, eb_reserve, cfl_id),
        )
        conn.commit()

        resolver = IdentityResolver(conn)
        cfl_aliases = resolver.canonical_team_aliases(
            (eb_reserve,), country="India", competition_id=cfl_id
        )
        isl_aliases = resolver.canonical_team_aliases(
            (eb_reserve,), country="India", competition_id=isl_id
        )
        assert "east bengal ii" in cfl_aliases[eb_reserve]
        assert "east bengal ii" not in isl_aliases[eb_reserve]

        cfl_idx = load_competition_team_index(conn, cfl_id)
        isl_idx = load_competition_team_index(conn, isl_id)
        assert cfl_idx.resolve(None, ("East Bengal Club II",)) == eb_reserve
        assert cfl_idx.resolve(None, ("East Bengal Reserves",)) == eb_reserve
        assert isl_idx.resolve(None, ("East Bengal FC",)) == eb_senior
        assert isl_idx.resolve(None, ("East Bengal Club II",)) is None


def test_validate_standing_table_supports_placement_and_play_out_continuation() -> None:
    t1, t2, t3, t4 = uuid4(), uuid4(), uuid4(), uuid4()
    placement = validate_standing_table(
        "PLACEMENT GROUP",
        "",
        [
            StandingRowInput(t1, 7, 36, 14, 9, 13, 43, 40, 3, 51),
            StandingRowInput(t2, 8, 36, 12, 12, 12, 39, 44, -5, 48),
            StandingRowInput(t3, 9, 36, 12, 11, 13, 40, 41, -1, 47),
            StandingRowInput(t4, 10, 36, 12, 9, 15, 32, 43, -11, 45),
        ],
        season_label="2026",
    )
    assert placement is not None
    assert [r.position for r in placement.rows] == [7, 8, 9, 10]

    play_out = validate_standing_table(
        "FIRST STAGE PLAY OUT",
        "",
        [
            StandingRowInput(t1, 7, 16, 8, 3, 5, 27, 19, 8, 27),
            StandingRowInput(t2, 8, 16, 6, 6, 4, 20, 15, 5, 24),
        ],
        season_label="2026",
    )
    assert play_out is not None

    # Non-contiguous rows and regular-stage non-1-based rows must still fail.
    assert (
        validate_standing_table(
            "PLACEMENT GROUP",
            "",
            [
                StandingRowInput(t1, 7, 36, 14, 9, 13, 43, 40, 3, 51),
                StandingRowInput(t2, 9, 36, 12, 12, 12, 39, 44, -5, 48),
            ],
            season_label="2026",
        )
        is None
    )
    assert (
        validate_standing_table(
            "MAIN",
            "",
            [
                StandingRowInput(t1, 7, 36, 14, 9, 13, 43, 40, 3, 51),
                StandingRowInput(t2, 8, 36, 12, 12, 12, 39, 44, -5, 48),
            ],
            season_label="2026",
        )
        is None
    )


def test_persist_competition_tables_checks_multi_group_per_stage(monkeypatch) -> None:
    from unittest.mock import MagicMock

    from football.product import soccerway_standings
    from football.product.standings_snapshots import CompetitionTeamIndex
    from football.providers.soccerway import SoccerwayStandingRow, SoccerwayStandingTable

    comp_id = uuid4()
    t1, t2, t3, t4 = uuid4(), uuid4(), uuid4(), uuid4()
    fake_idx = CompetitionTeamIndex(
        participant_ids=frozenset({t1, t2, t3, t4}),
        active_ids=frozenset({t1, t2, t3, t4}),
        active_by_name={"a": {t1}, "b": {t2}, "c": {t3}, "d": {t4}},
        all_by_name={"a": {t1}, "b": {t2}, "c": {t3}, "d": {t4}},
        active_by_stripped={"a": {t1}, "b": {t2}, "c": {t3}, "d": {t4}},
        all_by_stripped={"a": {t1}, "b": {t2}, "c": {t3}, "d": {t4}},
        verified_ids=frozenset({t1, t2, t3, t4}),
    )
    monkeypatch.setattr(
        soccerway_standings, "load_competition_team_index", lambda *_a, **_kw: fake_idx
    )
    monkeypatch.setattr(soccerway_standings, "_lookup_team_id", lambda *_a, **_kw: None)
    persisted_scopes: list[tuple[str, str]] = []

    def fake_persist(_conn, _cid, _season, validated, *_a, **_kw):
        persisted_scopes.append((validated.stage, validated.group_name))
        return uuid4()

    monkeypatch.setattr(soccerway_standings, "persist_standings_snapshot", fake_persist)

    now = datetime.now(UTC)
    tables = [
        SoccerwayStandingTable(
            stage_name="Tabla Anual",
            group_name="",
            rows=(
                SoccerwayStandingRow(1, "1", "A", 1, 1, 0, 0, 2, 0, 2, 3),
                SoccerwayStandingRow(2, "2", "B", 1, 0, 0, 1, 0, 2, -2, 0),
            ),
            fetched_at=now,
        ),
        SoccerwayStandingTable(
            stage_name="Apertura",
            group_name="Group A",
            rows=(
                SoccerwayStandingRow(1, "1", "A", 1, 1, 0, 0, 2, 0, 2, 3),
                SoccerwayStandingRow(2, "2", "B", 1, 0, 0, 1, 0, 2, -2, 0),
            ),
            fetched_at=now,
        ),
        SoccerwayStandingTable(
            stage_name="Apertura",
            group_name="Group B",
            rows=(
                SoccerwayStandingRow(1, "3", "C", 1, 1, 0, 0, 1, 0, 1, 3),
                SoccerwayStandingRow(2, "4", "D", 1, 0, 0, 1, 0, 1, -1, 0),
            ),
            fetched_at=now,
        ),
    ]
    summary = {"tables_persisted": 0, "tables_skipped": 0, "synthetic_tables_skipped": 0}
    persisted, skipped, err = soccerway_standings._persist_competition_tables(
        MagicMock(), comp_id, "2026", tables, now, summary
    )
    assert (persisted, skipped, err) == (3, 0, None)
    assert persisted_scopes == [
        ("TABLA ANUAL", ""),
        ("APERTURA", "group a"),
        ("APERTURA", "group b"),
    ]


def test_is_no_standings_expected_distinguishes_knockout_vs_group_cups() -> None:
    from unittest.mock import MagicMock

    from football.product.soccerway_standings import _is_no_standings_expected

    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    assert _is_no_standings_expected(conn, uuid4(), "CUP", "FA Cup") is True
    assert _is_no_standings_expected(conn, uuid4(), "UNKNOWN", "Trofeo de Campeones") is True
    assert _is_no_standings_expected(conn, uuid4(), "LEAGUE", "Premier League") is False

    conn.execute.return_value.fetchone.return_value = (1,)
    assert _is_no_standings_expected(conn, uuid4(), "CUP", "Uzbekistan Cup") is False


def test_strip_club_affixes_normalizes_reserve_suffix_without_senior_collision() -> None:
    from football.product.standings_snapshots import _strip_club_affixes

    assert _strip_club_affixes("velez sarsfield 2") == "velez sarsfield ii"
    assert _strip_club_affixes("velez sarsfield res") == "velez sarsfield ii"
    assert _strip_club_affixes("anderlecht u23") == "anderlecht ii"
    assert _strip_club_affixes("velez sarsfield") == "velez sarsfield"


def test_fold_strips_soft_hyphen_and_format_characters() -> None:
    from football.identity.names import fold, normalize_team_name

    assert fold("Ath\u00adlet\u00adic Club") == "athletic club"
    assert normalize_team_name("Ath\u00adlet\u00adic Club") == "athletic"


def test_competition_team_index_reserve_u23_equivalence_and_active_verified_preference() -> None:
    from football.identity.names import normalize_team_name, team_category
    from football.product.standings_snapshots import CompetitionTeamIndex, _strip_club_affixes

    anderlecht_ii = uuid4()
    gent_ii = uuid4()
    atalanta_ii = uuid4()
    atalanta_senior = uuid4()
    frosinone_stale = uuid4()
    frosinone_active = uuid4()
    seraing_stale = uuid4()
    seraing_active = uuid4()
    xerez_active = uuid4()
    standard_w = uuid4()

    teams = {
        anderlecht_ii: "RSC Anderlecht II",
        gent_ii: "KAA Gent II",
        atalanta_ii: "Atalanta II",
        atalanta_senior: "Atalanta",
        frosinone_stale: "Frosinone Calcio",
        frosinone_active: "Frosinone",
        seraing_stale: "Seraing",
        seraing_active: "Seraing United",
        xerez_active: "Xerez Deportivo",
        standard_w: "Standard Liege W",
    }
    verified_by_name: dict[str, set[UUID]] = {}
    verified_by_stripped: dict[str, set[UUID]] = {}
    team_categories: dict[UUID, frozenset[str]] = {}
    for tid, name in teams.items():
        norm = normalize_team_name(name)
        verified_by_name.setdefault(norm, set()).add(tid)
        verified_by_stripped.setdefault(_strip_club_affixes(norm), set()).add(tid)
        team_categories[tid] = team_category(name)

    counts = {
        anderlecht_ii: 5,
        gent_ii: 5,
        atalanta_ii: 5,
        atalanta_senior: 5,
        frosinone_stale: 0,
        frosinone_active: 5,
        seraing_stale: 0,
        seraing_active: 5,
        xerez_active: 5,
        standard_w: 5,
    }
    all_ids = frozenset(teams.keys())
    idx = CompetitionTeamIndex(
        participant_ids=all_ids,
        active_ids=all_ids,
        active_by_name=verified_by_name,
        all_by_name=verified_by_name,
        active_by_stripped=verified_by_stripped,
        all_by_stripped=verified_by_stripped,
        verified_ids=all_ids,
        verified_by_name=verified_by_name,
        verified_by_stripped=verified_by_stripped,
        verified_fixture_counts=counts,
        team_categories=team_categories,
        comp_is_youth=False,
    )

    assert idx.resolve(None, ("Anderlecht U23",)) == anderlecht_ii
    assert idx.resolve(None, ("Gent U23",)) == gent_ii
    # Reserve U23 matches Atalanta II, never Atalanta senior
    assert idx.resolve(None, ("Atalanta U23",)) == atalanta_ii
    assert idx.resolve(None, ("Atalanta",)) == atalanta_senior
    # Active verified team preferred over stale 0-fixture mapped_id
    assert idx.resolve(frosinone_stale, ("Frosinone Calcio",)) == frosinone_active
    assert idx.resolve(seraing_stale, ("Seraing",)) == seraing_active
    assert idx.resolve(None, ("Xerez Deportivo FC",)) == xerez_active
    # Men's name must never match women's team
    assert idx.resolve(None, ("Standard Liege",)) is None

    # In a youth competition, U23 must NOT cross-match II
    youth_idx = CompetitionTeamIndex(
        participant_ids=all_ids,
        active_ids=all_ids,
        active_by_name=verified_by_name,
        all_by_name=verified_by_name,
        active_by_stripped=verified_by_stripped,
        all_by_stripped=verified_by_stripped,
        verified_ids=all_ids,
        verified_by_name=verified_by_name,
        verified_by_stripped=verified_by_stripped,
        verified_fixture_counts=counts,
        team_categories=team_categories,
        comp_is_youth=True,
    )
    assert youth_idx.resolve(None, ("Anderlecht U23",)) is None


def test_check_partial_table_regression_blocks_truncated_tables() -> None:
    from unittest.mock import MagicMock

    from football.product.standings_snapshots import check_partial_table_regression

    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (20,)
    assert check_partial_table_regression(conn, uuid4(), "2026", "", "", 4) == (True, 20)
    assert check_partial_table_regression(conn, uuid4(), "2026", "", "", 14) == (True, 20)
    assert check_partial_table_regression(conn, uuid4(), "2026", "", "", 20) == (False, 20)

    # Allow 1-team withdrawal (e.g. 16 -> 15)
    conn.execute.return_value.fetchone.return_value = (16,)
    assert check_partial_table_regression(conn, uuid4(), "2026", "", "", 15) == (False, 16)
    assert check_partial_table_regression(conn, uuid4(), "2026", "", "", 5) == (True, 16)


def test_standings_coverage_report_includes_incomplete_and_round_mismatch() -> None:
    from unittest.mock import MagicMock

    from football.product.soccerway_standings import standings_coverage_report

    conn = MagicMock()
    # 10 sequential execute() calls in standings_coverage_report:
    # 1: totals.fetchall(), 2: provider_rows.fetchall(), 3: mapped_by_provider_rows.fetchall(),
    # 4: fixture_row.fetchone(), 5: team_cov_row.fetchone(), 6: drilldown_rows.fetchall(),
    # 7: incomplete_cov_rows.fetchall(), 8: round_mismatch_row.fetchone(),
    # 9: rejected_row.fetchone(), 10: status_rows.fetchall()
    c1 = MagicMock()
    c1.fetchall.return_value = []
    c2 = MagicMock()
    c2.fetchall.return_value = []
    c3 = MagicMock()
    c3.fetchall.return_value = []
    c4 = MagicMock()
    c4.fetchone.return_value = (10, 8, 1, 1, 0, 2, 0, 0, 0, 2, 0, 0, 0)
    c5 = MagicMock()
    c5.fetchone.return_value = (20, 18)
    c6 = MagicMock()
    c6.fetchall.return_value = []
    c7 = MagicMock()
    now = datetime.now(UTC)
    c7.fetchall.return_value = [
        (
            "676e6788-daf3-5555-b1a0-ca35a2d06819",
            "Challenger Pro League",
            "Belgium",
            "2026",
            16,
            15,
            2,
            ["RSC Anderlecht II", "Seraing United"],
            now,
            "soccerway",
            ["11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"],
            "",
        )
    ]
    c8 = MagicMock()
    c8.fetchone.return_value = (67,)
    c9 = MagicMock()
    c9.fetchone.return_value = (3, 1)
    c10 = MagicMock()
    c10.fetchall.return_value = [("COMPLETE_CURRENT", 194), ("PARTIAL", 21), ("UNAVAILABLE", 1)]
    conn.execute.side_effect = [c1, c2, c3, c4, c5, c6, c7, c8, c9, c10]

    report = standings_coverage_report(conn)
    assert report["round_group_mismatch_count"] == 67
    assert report["rejected_snapshots_14d"] == {"incomplete": 3, "invalid": 1}
    assert report["status_breakdown"] == {
        "COMPLETE_CURRENT": 194,
        "PARTIAL": 21,
        "UNAVAILABLE": 1,
    }
    assert len(report["incomplete_coverage_competitions"]) == 1
    assert report["incomplete_coverage_competitions"][0]["missing_teams"] == 2
    assert report["incomplete_coverage_competitions"][0]["missing_team_sample"] == [
        "RSC Anderlecht II",
        "Seraing United",
    ]
    assert report["incomplete_coverage_competitions"][0]["missing_team_ids"] == [
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
    ]
    assert report["incomplete_coverage_competitions"][0]["status"] == "PARTIAL"


def test_u18_u19_never_cross_matches_reserve_while_u21_u23_does() -> None:
    from football.identity.names import normalize_team_name, team_category
    from football.product.standings_snapshots import CompetitionTeamIndex, _strip_club_affixes

    darmstadt_ii = uuid4()
    genk_ii = uuid4()
    derby_ii = uuid4()
    ambig_a = uuid4()
    ambig_b = uuid4()

    teams = {
        darmstadt_ii: "Darmstadt 98 II",
        genk_ii: "KRC Genk II",
        derby_ii: "Derby County II",
        ambig_a: "Club Alpha II",
        ambig_b: "Club Alpha B",
    }
    verified_by_name: dict[str, set[UUID]] = {}
    verified_by_stripped: dict[str, set[UUID]] = {}
    team_categories: dict[UUID, frozenset[str]] = {}
    for tid, name in teams.items():
        norm = normalize_team_name(name)
        verified_by_name.setdefault(norm, set()).add(tid)
        verified_by_stripped.setdefault(_strip_club_affixes(norm), set()).add(tid)
        team_categories[tid] = team_category(name)

    counts = {darmstadt_ii: 5, genk_ii: 5, derby_ii: 5, ambig_a: 4, ambig_b: 4}
    all_ids = frozenset(teams.keys())
    idx = CompetitionTeamIndex(
        participant_ids=all_ids,
        active_ids=all_ids,
        active_by_name=verified_by_name,
        all_by_name=verified_by_name,
        active_by_stripped=verified_by_stripped,
        all_by_stripped=verified_by_stripped,
        verified_ids=all_ids,
        verified_by_name=verified_by_name,
        verified_by_stripped=verified_by_stripped,
        verified_fixture_counts=counts,
        team_categories=team_categories,
        comp_is_youth=False,
    )

    assert idx.resolve(None, ("Darmstadt U21",)) == darmstadt_ii
    assert idx.resolve(None, ("Genk U23",)) == genk_ii
    # U18/U19 must NEVER cross-match II/B reserve team
    assert idx.resolve(None, ("Derby County U18",)) is None
    assert idx.resolve(None, ("Genk U19",)) is None
    # Ambiguous two-team match with equal fixture counts returns None
    assert idx.resolve(None, ("Club Alpha U23",)) is None


def test_validate_snapshot_promotion_blocks_membership_substitution_and_played_regression() -> None:
    from unittest.mock import MagicMock

    from football.product.standings_snapshots import (
        StandingRowInput,
        ValidatedStandingTable,
        validate_snapshot_promotion,
        validate_standing_table,
    )

    comp_id = uuid4()
    snap_id = uuid4()
    prev_teams = [uuid4() for _ in range(10)]

    def _make_table(team_ids: list[UUID], played: int) -> ValidatedStandingTable:
        rows = [
            StandingRowInput(
                team_id=tid,
                position=idx + 1,
                played=played,
                won=played // 2,
                drawn=0,
                lost=played - (played // 2),
                goals_for=played,
                goals_against=played,
                goal_difference=0,
                points=(played // 2) * 3,
            )
            for idx, tid in enumerate(team_ids)
        ]
        table = validate_standing_table("", "", rows, season_label="2026")
        assert table is not None
        return table

    # Case 1: Same 10-team row count, but completely different teams -> MEMBERSHIP_REGRESSION
    conn = MagicMock()
    c_snap = MagicMock()
    c_snap.fetchone.return_value = (snap_id, 10)
    c_entries = MagicMock()
    c_entries.fetchall.return_value = [(tid, 12) for tid in prev_teams]
    conn.execute.side_effect = [c_snap, c_entries]
    other_teams = [uuid4() for _ in range(10)]
    res = validate_snapshot_promotion(conn, comp_id, "2026", _make_table(other_teams, 12))
    assert not res.allowed
    assert res.reason == "MEMBERSHIP_REGRESSION"
    assert res.overlap_count == 0

    # Case 2: Same 10 teams, but played dropped from 15 to 2 -> PLAYED_REGRESSION
    conn = MagicMock()
    c_snap2 = MagicMock()
    c_snap2.fetchone.return_value = (snap_id, 10)
    c_entries2 = MagicMock()
    c_entries2.fetchall.return_value = [(tid, 15) for tid in prev_teams]
    conn.execute.side_effect = [c_snap2, c_entries2]
    res2 = validate_snapshot_promotion(conn, comp_id, "2026", _make_table(prev_teams, 2))
    assert not res2.allowed
    assert res2.reason == "PLAYED_REGRESSION"

    # Case 3: New season with no prior COMPLETE snapshot -> allowed
    conn = MagicMock()
    c_snap3 = MagicMock()
    c_snap3.fetchone.return_value = None
    conn.execute.side_effect = [c_snap3]
    res3 = validate_snapshot_promotion(conn, comp_id, "2027", _make_table(other_teams, 1))
    assert res3.allowed
    assert res3.reason is None

    # Case 4: Previous 20-team COMPLETE snapshot matches 100%, even when expected_team_ids
    # is inflated (>40) by unmerged duplicate fixture teams -> allowed (not EXPECTED_PARTICIPANTS_MISSING)
    pl_teams = [uuid4() for _ in range(20)]
    inflated_expected = frozenset(pl_teams + [uuid4() for _ in range(25)])
    conn = MagicMock()
    c_snap4 = MagicMock()
    c_snap4.fetchone.return_value = (snap_id, 20)
    c_entries4 = MagicMock()
    c_entries4.fetchall.return_value = [(tid, 16) for tid in pl_teams]
    conn.execute.side_effect = [c_snap4, c_entries4]
    res4 = validate_snapshot_promotion(
        conn, comp_id, "2026", _make_table(pl_teams, 16), expected_team_ids=inflated_expected
    )
    assert res4.allowed
    assert res4.reason is None


def test_persist_standings_snapshot_supports_incomplete_and_rejects_invalid_status() -> None:
    from unittest.mock import MagicMock

    import pytest
    from football.product.standings_snapshots import (
        StandingRowInput,
        persist_standings_snapshot,
        validate_standing_table,
    )

    table = validate_standing_table(
        "",
        "",
        [
            StandingRowInput(uuid4(), 1, 1, 1, 0, 0, 2, 0, 2, 3),
            StandingRowInput(uuid4(), 2, 1, 0, 0, 1, 0, 2, -2, 0),
        ],
        season_label="2026",
    )
    assert table is not None

    with pytest.raises(ValueError, match="Unsupported validation_status"):
        persist_standings_snapshot(
            MagicMock(),
            uuid4(),
            "2026",
            table,
            "soccerway",
            datetime.now(UTC),
            validation_status="BOGUS",
        )


def test_plan_standings_recovery_dry_run_inventory() -> None:
    from unittest.mock import MagicMock

    from football.product.soccerway_standings import plan_standings_recovery

    conn = MagicMock()
    now = datetime.now(UTC)
    conn.execute.return_value.fetchall.return_value = [
        (
            "676e6788-daf3-5555-b1a0-ca35a2d06819",
            "Challenger Pro League",
            "Belgium",
            "2026",
            "",
            now,
            now,
            0,
            2,
            "INCOMPLETE_COVERAGE",
        )
    ]
    plan = plan_standings_recovery(conn, limit=10)
    assert plan["dry_run"] is True
    assert plan["total_candidates"] == 1
    assert plan["items"][0]["reason"] == "INCOMPLETE_COVERAGE"
    assert plan["items"][0]["missing_teams"] == 2


def test_sync_latest_and_upsert_reject_membership_regression_under_lock() -> None:
    from unittest.mock import MagicMock

    from football.product.standings_backfill import _should_promote_to_latest_standings
    from football.product.standings_snapshots import StandingRowInput, validate_standing_table
    from football.product.sync_storage import ProductStorageMixin

    comp_id = uuid4()
    now = datetime.now(UTC)
    existing_teams = [uuid4() for _ in range(8)]
    other_teams = [uuid4() for _ in range(8)]

    cursor = MagicMock()
    c_lock = MagicMock()
    c_existing = MagicMock()
    c_existing.fetchall.return_value = [
        (tid, now - timedelta(hours=1), "2026") for tid in existing_teams
    ]
    c_new = MagicMock()
    c_new.fetchall.return_value = [(tid,) for tid in other_teams]
    cursor.execute.side_effect = [c_new, c_lock, c_existing]
    assert _should_promote_to_latest_standings(cursor, comp_id, [uuid4()], now, "2026") is False

    table = validate_standing_table(
        "",
        "",
        [
            StandingRowInput(tid, idx + 1, 5, 2, 1, 2, 5, 5, 0, 7)
            for idx, tid in enumerate(other_teams)
        ],
        season_label="2026",
    )
    assert table is not None
    storage_conn = MagicMock()
    storage_cursor = MagicMock()
    storage_conn.cursor.return_value.__enter__.return_value = storage_cursor
    storage_cursor.execute.side_effect = [c_lock, c_existing]

    class _Storage(ProductStorageMixin):
        def __init__(self, conn: Any) -> None:
            self.connection = conn

    storage = _Storage(storage_conn)
    assert storage._upsert_latest_standings(comp_id, "2026", [table], "api_football", now) == 0


def test_allows_latest_standings_promotion_rejects_played_regression() -> None:
    from unittest.mock import MagicMock

    from football.product.standings_snapshots import allows_latest_standings_promotion

    comp_id = uuid4()
    now = datetime.now(UTC)
    teams = [uuid4() for _ in range(8)]
    cursor = MagicMock()
    c_lock = MagicMock()
    c_existing = MagicMock()
    c_existing.fetchall.return_value = [
        (tid, now - timedelta(hours=1), "2026", 12) for tid in teams
    ]
    cursor.execute.side_effect = [c_lock, c_existing]
    assert (
        allows_latest_standings_promotion(
            cursor,
            comp_id,
            new_team_ids=set(teams),
            target_season="2026",
            newest_observed_at=now,
            new_played_by_team={tid: 4 for tid in teams},
        )
        is False
    )


def test_competition_team_index_blocks_cross_category_mapped_id_and_normalizes_jong_iii() -> None:
    from football.identity.names import normalize_team_name
    from football.product.standings_snapshots import CompetitionTeamIndex, _strip_club_affixes

    assert _strip_club_affixes(normalize_team_name("Jong Ajax")) == "ajax ii"
    assert _strip_club_affixes(normalize_team_name("Ajax III")) == "ajax ii"
    assert _strip_club_affixes(normalize_team_name("Ajax (Am)")) == "ajax ii"

    women_id = uuid4()
    index = CompetitionTeamIndex(
        participant_ids=frozenset(),
        active_ids=frozenset(),
        active_by_name={},
        all_by_name={},
        active_by_stripped={},
        all_by_stripped={},
        team_categories={women_id: frozenset({"women"})},
    )
    assert index.resolve(women_id, ("Standard Liege",)) is None


def test_invalidate_standings_after_identity_change_resets_backoff(monkeypatch: Any) -> None:
    from unittest.mock import MagicMock

    import football.product.standings_backfill as standings_backfill
    from football.product.standings_snapshots import invalidate_standings_after_identity_change

    team_id = uuid4()
    comp_id = uuid4()
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [(comp_id,)]
    synced: list[list[UUID]] = []

    def _fake_sync(_conn: Any, competition_ids: Any = None) -> int:
        synced.append(list(competition_ids or []))
        return 1

    monkeypatch.setattr(
        standings_backfill, "sync_latest_product_standings_from_snapshots", _fake_sync
    )
    assert invalidate_standings_after_identity_change(conn, team_ids=(team_id,)) == 1
    assert synced == [[comp_id]]
    assert conn.execute.call_count == 2


def test_plan_standings_recovery_surfaces_withheld_ambiguous_and_providers() -> None:
    from unittest.mock import MagicMock

    from football.product.soccerway_standings import plan_standings_recovery

    conn = MagicMock()
    now = datetime.now(UTC)
    conn.execute.return_value.fetchall.return_value = [
        (
            "676e6788-daf3-5555-b1a0-ca35a2d06819",
            "Sample League",
            "Belgium",
            "2026",
            "AMBIGUOUS_IDENTITY: collision",
            now,
            None,
            2,
            3,
            "ERROR_RETRY",
            ["api_football", "soccerway"],
            1,
            "WITHHELD_AMBIGUOUS",
        )
    ]
    plan = plan_standings_recovery(conn, limit=5)
    assert plan["total_candidates"] == 1
    item = plan["items"][0]
    assert item["action"] == "WITHHELD_AMBIGUOUS"
    assert item["available_providers"] == ["api_football", "soccerway"]
    assert item["rejected_snapshots_14d"] == 1


def test_plan_standings_recovery_computes_cross_provider_routing() -> None:
    from unittest.mock import MagicMock

    from football.product.soccerway_standings import plan_standings_recovery

    conn = MagicMock()
    now = datetime.now(UTC)
    conn.execute.return_value.fetchall.return_value = [
        (
            "11111111-1111-5111-8111-111111111111",
            "Cross-Provider League",
            "England",
            "2026",
            "NO_STANDINGS_FEED",
            now,
            None,
            1,
            2,
            "INCOMPLETE_COVERAGE",
            ["api_football", "fotmob", "soccerway"],
            0,
            "RECOVER",
            {"soccerway": "NO_STANDINGS_FEED"},
        ),
        (
            "22222222-2222-5222-8222-222222222222",
            "No Route League",
            "England",
            "2026",
            "NO_STANDINGS_FEED",
            now,
            None,
            1,
            2,
            "INCOMPLETE_COVERAGE",
            ["fotmob", "soccerway"],
            0,
            "RECOVER",
            {"soccerway": "NO_STANDINGS_FEED"},
        ),
    ]
    plan = plan_standings_recovery(conn, limit=10)
    assert plan["total_candidates"] == 2
    first, second = plan["items"]
    assert first["action"] == "RECOVER"
    assert first["recommended_provider"] == "api_football"
    assert first["rejected_providers"] == {
        "fotmob": "NOT_STANDINGS_PROVIDER",
        "soccerway": "NO_STANDINGS_FEED",
    }
    assert second["action"] == "NO_PROVIDER_ROUTE"
    assert second["recommended_provider"] is None


def test_recover_standings_cross_provider_fallback_and_resilience_in_db(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from football.product.fixture_attribution import fixture_attribution
    from football.product.football_data_org import FootballDataResponse
    from football.product.soccerway_standings import recover_standings
    from football.product.standings_snapshots import (
        StandingRowInput,
        validate_and_persist_standings_snapshot,
        validate_standing_table,
    )

    from tests.integration.provider_control import admit_provider

    with _db_connection() as conn:
        conn.rollback()
        conn.autocommit = True
        comp_id = uuid4()
        team_ids = [uuid4() for _ in range(6)]
        now = datetime.now(UTC)
        season_id = uuid4()
        comp_name = f"Test Cross Provider {comp_id.hex[:8]}"

        with conn.transaction():
            admit_provider(conn, "api_football")
            admit_provider(conn, "football_data_org")
            conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
            conn.execute(
                """
                INSERT INTO football.product_competitions (
                    competition_id, name, country, continent, season_label,
                    competition_type, availability_status, source_roles, updated_at
                ) VALUES (
                    %s, %s, 'England', 'Europe', '2026', 'LEAGUE',
                    'NO_STANDINGS', '{}'::jsonb, %s
                )
                """,
                (comp_id, comp_name, now),
            )
            conn.execute(
                """
                INSERT INTO football.seasons (id, competition_id)
                VALUES (%s, %s)
                ON CONFLICT DO NOTHING
                """,
                (season_id, comp_id),
            )
            for idx, tid in enumerate(team_ids):
                conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (tid,))
                conn.execute(
                    """
                    INSERT INTO football.product_teams (team_id, name, country, updated_at)
                    VALUES (%s, %s, 'England', %s)
                    """,
                    (tid, f"Recovery Team {idx} {tid.hex[:6]}", now),
                )
            src_snap_id = uuid4()
            for p_code, p_comp_id in (
                ("soccerway", f"sw-{comp_id.hex[:8]}"),
                ("football_data_org", "TST"),
            ):
                pid = uuid4()
                conn.execute(
                    """
                    INSERT INTO football.providers (id, code, name, source_type)
                    VALUES (%s, %s, %s, 'manual')
                    ON CONFLICT (code) DO NOTHING
                    """,
                    (pid, p_code, p_code),
                )
                real_pid = conn.execute(
                    "SELECT id FROM football.providers WHERE code = %s", (p_code,)
                ).fetchone()[0]
                snap_for_prov = uuid4()
                src_snap_id = snap_for_prov
                conn.execute(
                    """
                    INSERT INTO football.source_snapshots (
                        id, provider_id, source_identity, source_revision,
                        acquired_at, manifest_path, manifest_sha256, status
                    ) VALUES (
                        %s, %s, %s, 'rev-1', %s, 'raw/fix.json', repeat('d', 64), 'validated'
                    )
                    """,
                    (snap_for_prov, real_pid, f"recovery-seed-{p_code}-{comp_id}", now),
                )
                conn.execute(
                    """
                    INSERT INTO football.competition_provider_mappings (
                        id, competition_id, provider_id, provider_competition_id,
                        valid_from, first_seen_at, last_seen_at,
                        mapping_method, mapping_confidence, source_snapshot_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'manual', 1.0, %s)
                    """,
                    (uuid4(), comp_id, real_pid, p_comp_id, now, now, now, snap_for_prov),
                )
            for idx in range(0, len(team_ids), 2):
                fid = uuid4()
                conn.execute(
                    "INSERT INTO football.matches (id, competition_id, season_id)"
                    " VALUES (%s, %s, %s)",
                    (fid, comp_id, season_id),
                )
                with fixture_attribution(conn, src_snap_id):
                    conn.execute(
                        """
                        INSERT INTO football.product_fixtures (
                            fixture_id, competition_id, home_team_id, away_team_id,
                            kickoff_at, status, forecast_availability,
                            identity_status, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, 'SCHEDULED',
                            'NOT_ENOUGH_HISTORY', 'VERIFIED', %s
                        )
                        """,
                        (
                            fid,
                            comp_id,
                            team_ids[idx],
                            team_ids[idx + 1],
                            now + timedelta(days=2),
                            now,
                        ),
                    )
            conn.execute(
                """
                INSERT INTO football.product_provider_refresh_state (
                    provider_code, resource_name, last_attempt_at, next_attempt_at,
                    failed_requests, last_error
                ) VALUES ('soccerway', %s, %s, %s, 1, 'NO_STANDINGS_FEED')
                """,
                (f"standings-sync:{comp_id}", now, now + timedelta(days=7)),
            )

        class _FakeFootballDataClient:
            def __init__(self) -> None:
                self.calls = 0

            def standings(self, competition_code: str, season: int) -> FootballDataResponse:
                self.calls += 1
                rows = [
                    {
                        "position": idx + 1,
                        "playedGames": 10,
                        "won": 5,
                        "draw": 2,
                        "lost": 3,
                        "goalsFor": 15,
                        "goalsAgainst": 10,
                        "goalDifference": 5,
                        "points": 17 - idx,
                        "team": {"id": 9000 + idx, "name": f"Recovery Team {idx} {tid.hex[:6]}"},
                    }
                    for idx, tid in enumerate(team_ids)
                ]
                return FootballDataResponse(
                    path=f"/competitions/{competition_code}/standings",
                    fetched_at=now,
                    raw=b"{}",
                    rows=tuple(rows),
                )

        fd_client = _FakeFootballDataClient()
        monkeypatch.setattr(
            "football.product.sync_storage.ProductStorageMixin._fallback_team_id",
            lambda _self, team, _snap_id, _obs: team_ids[int(team["id"]) - 9000],
        )

        # 1. Cross-provider recovery: Soccerway NO_STANDINGS_FEED -> football_data_org succeeds.
        summary = recover_standings(
            conn,
            football_data_client=fd_client,
            data_root=tmp_path,
            competition=comp_name,
            limit=5,
        )
        assert summary["recovered"] == 1, summary["results"][0]["detail"]
        assert summary["by_provider"] == {"football_data_org": 1}

        # 2. Idempotent retry: re-running after recovery finds no incomplete work for this comp.
        retry_summary = recover_standings(
            conn,
            football_data_client=fd_client,
            data_root=tmp_path,
            competition=comp_name,
            limit=5,
        )
        assert retry_summary["attempted"] == 0

        # 3. Conflicting second-provider snapshot with played regression is rejected INCOMPLETE.
        regressed = validate_standing_table(
            "",
            "",
            [
                StandingRowInput(tid, idx + 1, 2, 1, 0, 1, 2, 2, 0, 3)
                for idx, tid in enumerate(team_ids)
            ],
            season_label="2026",
        )
        assert regressed is not None
        _, check = validate_and_persist_standings_snapshot(
            conn,
            comp_id,
            "2026",
            regressed,
            "api_football",
            now + timedelta(minutes=5),
        )
        assert check.allowed is False
        assert check.reason == "PLAYED_REGRESSION"


def test_plan_standings_recovery_due_only_backoff_and_no_feed_routing() -> None:
    from football.product.soccerway_standings import plan_standings_recovery

    now = datetime.now(UTC)
    comp_id = uuid4()
    comp_name = f"NoFeed Fallback {comp_id.hex[:8]}"

    with _db_connection() as conn:
        conn.rollback()
        conn.autocommit = True
        with conn.transaction():
            conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
            conn.execute(
                """
                INSERT INTO football.product_competitions (
                    competition_id, name, country, continent, season_label,
                    competition_type, availability_status, source_roles, updated_at
                ) VALUES (
                    %s, %s, 'Brazil', 'South America', '2026', 'LEAGUE',
                    'NO_STANDINGS', '{}'::jsonb, %s
                )
                """,
                (comp_id, comp_name, now),
            )
            af_id = conn.execute(
                "SELECT id FROM football.providers WHERE code = 'api_football'"
            ).fetchone()[0]
            snap_id = uuid4()
            conn.execute(
                """
                INSERT INTO football.source_snapshots (
                    id, provider_id, source_identity, source_revision,
                    acquired_at, manifest_path, manifest_sha256, status
                ) VALUES (
                    %s, %s, %s, 'rev-1', %s, 'raw/fix.json', repeat('d', 64), 'validated'
                )
                """,
                (snap_id, af_id, f"nofeed-seed-{comp_id}", now),
            )
            conn.execute(
                """
                INSERT INTO football.competition_provider_mappings (
                    id, competition_id, provider_id, provider_competition_id,
                    valid_from, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'manual', 1.0, %s)
                """,
                (
                    uuid4(),
                    comp_id,
                    af_id,
                    f"99{comp_id.int % 100000}",
                    now - timedelta(days=30),
                    now,
                    now,
                    snap_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO football.product_provider_refresh_state (
                    provider_code, resource_name, last_attempt_at, next_attempt_at,
                    failed_requests, last_error
                ) VALUES ('soccerway', %s, %s, %s, 1, 'NO_STANDINGS_FEED')
                """,
                (f"standings-sync:{comp_id}", now, now + timedelta(days=7)),
            )

        # Outside 15-day active window, NO_STANDINGS_FEED + api_football is still planned.
        plan = plan_standings_recovery(conn, competition=comp_name, due_only=True)
        assert plan["total_candidates"] == 1
        assert plan["items"][0]["recommended_provider"] == "api_football"

        # When api_football is in backoff, due_only=True skips it.
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO football.product_provider_refresh_state (
                    provider_code, resource_name, last_attempt_at, next_attempt_at,
                    failed_requests, last_error
                ) VALUES ('api_football', %s, %s, %s, 1, 'FETCH_ERROR: timeout')
                """,
                (f"standings-sync:{comp_id}", now, now + timedelta(minutes=30)),
            )
        backoff_plan = plan_standings_recovery(conn, competition=comp_name, due_only=True)
        assert backoff_plan["total_candidates"] == 0
        # Full dry-run (due_only=False) still shows it in inventory.
        full_plan = plan_standings_recovery(conn, competition=comp_name, due_only=False)
        assert full_plan["total_candidates"] == 1
