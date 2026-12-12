"""Eligible history reads each provider level once, and provider jobs read only their rows.

On 12 December 2026 one whole-history read called provider_model_input_at() 284,437 times
for 7 scopes and took 39-65 seconds. Provider jobs made that read for a handful of
fixtures, one of them while every other job waited for its identity lock.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from football.product.derived_standings import calculate_standings
from football.product.operational_observations import OperationalObservationMixin
from football.product.sync_forecasts import ProductForecastMixin
from psycopg import Connection

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import (
    NOW,
    _code,
    _decide,
    _goose,
    _mapping,
    _world,
)
from tests.integration.test_migration_20261205071015 import _fixture
from tests.integration.test_migration_20261205091210 import TRUST_ALL, _eligible_history, _now
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261212115817"
WHOLE = "SELECT * FROM football.product_eligible_history_at(%s) ORDER BY fixture_id"
# Any whole-history read fails; the team and fixture readers do not use this function.
REFUSE_WHOLE_HISTORY = """
CREATE OR REPLACE FUNCTION football.product_eligible_history_at(knowledge_time timestamptz)
RETURNS TABLE(fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, home_goals smallint, away_goals smallint, home_xg double precision,
    away_xg double precision, source_provider_code text, source_snapshot_id uuid,
    source_kickoff_precision text, known_at timestamptz)
LANGUAGE plpgsql STABLE AS $$ BEGIN RAISE EXCEPTION 'whole history read'; END $$"""


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        c.execute("SET matchforge.test_provider_onboarding = 'strict'")
        c.execute(TRUST_ALL)
        yield c
        c.rollback()


def _level_reads(c: Connection[Any]) -> int:
    row = c.execute(
        """SELECT coalesce(sum(calls),0) FROM pg_stat_xact_user_functions
           WHERE funcname='provider_model_input_at'"""
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_each_level_is_read_once_and_the_rows_stay_the_same() -> None:
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as c:
            c.execute("SET matchforge.test_provider_onboarding = 'strict'")
            c.execute(TRUST_ALL)
            full, limited = _code(), _code()
            for code in (full, limited):
                admit_provider(c, code)
                for _ in range(4):
                    _eligible_history(c, code, _world(c))
            _decide(c, limited, model_input_level="CONFIRMED_ONLY")
            at = _now(c)
            c.execute("SET track_functions='all'")
            before = c.execute(WHOLE, (at,)).fetchall()
            assert len(before) == 4
            # One read per decision is what the planner chose before this migration.
            assert _level_reads(c) == 8
        assert _goose(url, "up").returncode == 0
        with psycopg.connect(url) as c:
            c.execute("SET track_functions='all'")
            assert c.execute(WHOLE, (at,)).fetchall() == before
            assert _level_reads(c) == 2
        assert _goose(url, "down-to", PREVIOUS).returncode == 0
        with psycopg.connect(url) as c:
            assert c.execute(WHOLE, (at,)).fetchall() == before


def test_provider_jobs_never_read_the_whole_history(connection: Connection[Any]) -> None:
    c = connection
    code = _code()
    admit_provider(c, code)
    world, unrelated, unplayed = _world(c), _world(c), _world(c)
    snapshot = _eligible_history(c, code, world)
    _eligible_history(c, code, unrelated)
    for item in (world, unplayed):
        _fixture(c, item)
        _mapping(c, code, item, snapshot)
    natives = dict(
        cast(
            "list[tuple[UUID, str]]",
            c.execute("SELECT match_id, provider_match_id FROM football.match_provider_mappings"),
        )
    )
    c.execute(REFUSE_WHOLE_HISTORY)
    now, later = _now(c), NOW + timedelta(days=1)

    forecasts = cast("ProductForecastMixin", SimpleNamespace(connection=c))
    target = (unplayed["match"], world["home"], unplayed["away"], later)
    batched = ProductForecastMixin._batch_history(forecasts, [target], now)
    assert {team: [m.fixture_id for m, _ in rows] for team, rows in batched.items()} == {
        world["home"]: [world["match"]]
    }
    single = ProductForecastMixin._history_before(
        forecasts, later, unplayed["home"], world["away"], knowledge_cutoff=now
    )
    assert [match.fixture_id for match in single] == [world["match"]]

    assert calculate_standings(c, world["competition"], world["season"], now) == 2
    assert calculate_standings(c, unplayed["competition"], unplayed["season"], now) == 0

    seen: dict[str, Any] = {}

    def candidates(_rows: Any, mapped: dict[str, Any]) -> list[Any]:
        seen.update(mapped)
        return []

    observations = SimpleNamespace(
        connection=c, provider_code=code, _unchanged_digest_candidates=candidates
    )
    rows = [SimpleNamespace(provider_match_id=native) for native in natives.values()]
    OperationalObservationMixin._refresh_unchanged_mapped_observations(
        cast("OperationalObservationMixin", observations), cast("Any", rows)
    )
    assert {native: state[5] for native, state in seen.items()} == {
        natives[world["match"]]: True,
        natives[unplayed["match"]]: False,
    }
