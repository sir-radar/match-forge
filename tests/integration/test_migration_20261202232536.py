"""Result quarantines re-decide history once per statement, with per-fixture decisions."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.historical_backfill import HistoricalBackfillStore, HistoricalMatch
from football.product.identity_admission import admit_provider_mappings
from psycopg import Connection

from tests.integration.historical_source_fixture import test_snapshot as _test_snapshot


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def history_fixtures(connection: Connection[Any], tmp_path: Path, count: int) -> list[UUID]:
    """``count`` finished OpenFootball matches, each with a history row and decision."""
    kickoff = datetime(2026, 9, 5, 15, tzinfo=UTC)
    acquired = kickoff + timedelta(days=30)
    store = HistoricalBackfillStore(
        connection, "openfootball", "OpenFootball", "quarantine-statement-test-v1"
    )
    snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/quarantine-statement",
        source_revision="e" * 40,
        acquired_at=acquired,
        manifest_path="2026/test.quarantine.json",
    )
    ids = []
    for n in range(count):
        match = HistoricalMatch(
            provider_match_id=f"2026/test.quarantine#{n}",
            provider_competition_id="test.quarantine",
            competition_name="Quarantine Test League",
            country="World",
            division=1,
            season="2026",
            home_team_id=f"Quarantine Home {n}",
            home_team_name=f"Quarantine Home {n}",
            away_team_id=f"Quarantine Away {n}",
            away_team_name=f"Quarantine Away {n}",
            kickoff_at=kickoff + timedelta(days=n),
            kickoff_precision="EXACT",
            home_goals=n,
            away_goals=0,
            source_path="2026/test.quarantine.json",
        )
        assert store.import_match(match, snapshot, acquired) == "inserted"
        ids.append(match.provider_match_id)
    admit_provider_mappings(connection, tmp_path, "openfootball")
    rows = connection.execute(
        """SELECT mapping.match_id FROM football.match_provider_mappings mapping
             JOIN football.providers provider ON provider.id = mapping.provider_id
            WHERE provider.code = 'openfootball' AND mapping.provider_match_id = ANY(%s)
            ORDER BY mapping.provider_match_id""",
        (ids,),
    ).fetchall()
    return [row[0] for row in rows]


def latest(connection: Connection[Any], fixtures: list[UUID]) -> list[tuple[bool, str]]:
    return [
        row
        for fixture in fixtures
        if (
            row := connection.execute(
                """SELECT eligible, reason FROM football.product_match_history_decisions
                    WHERE fixture_id = %s ORDER BY decided_at DESC, decision_id DESC LIMIT 1""",
                (fixture,),
            ).fetchone()
        )
    ]


def test_quarantine_triggers_fire_once_per_statement(connection: Connection[Any]) -> None:
    triggers = connection.execute(
        """SELECT tgname, (tgtype & 1) = 1 FROM pg_trigger
            WHERE tgrelid = 'football.product_result_quarantines'::regclass
              AND tgname LIKE 'record_result_quarantine%%' ORDER BY tgname"""
    ).fetchall()
    assert triggers == [
        ("record_result_quarantine_inserts", False),
        ("record_result_quarantine_updates", False),
    ]


def test_one_statement_decides_each_fixture_and_release_restores_it(
    connection: Connection[Any], tmp_path: Path
) -> None:
    fixtures = history_fixtures(connection, tmp_path, 3)
    assert len(fixtures) == 3
    before = latest(connection, fixtures)
    assert len(before) == 3

    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id, reason, evidence)
           SELECT fixture, 'OPERATOR_HOLD', '{"test": true}' FROM unnest(%s::uuid[]) fixture""",
        (fixtures,),
    )
    assert latest(connection, fixtures) == [(False, "result quarantine")] * 3
    eligible = connection.execute(
        "SELECT count(*) FROM football.product_eligible_match_history WHERE fixture_id = ANY(%s)",
        (fixtures,),
    ).fetchone()
    assert eligible == (0,)

    connection.execute(
        """UPDATE football.product_result_quarantines
              SET released_at = clock_timestamp(), release_reason = 'test release'
            WHERE fixture_id = ANY(%s) AND released_at IS NULL""",
        (fixtures,),
    )
    assert latest(connection, fixtures) == before
