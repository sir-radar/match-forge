"""V3 M03: feature views read point-in-time qualified facts, and a later correction never
changes a view built at an earlier knowledge cutoff (R10 applicability)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from football.forecasting.family_views import (
    build_view,
    load_qualified_facts,
    load_qualified_facts_many,
)
from psycopg import Connection

from tests.integration.test_migration_20261122024430 import (
    OPERATIONAL_KICKOFF,
    _feed,
    _scope,
    _sync,
    writes_allowed,
)
from tests.integration.test_operational_provider_sync import _finished_with_history, connection

__all__ = ["connection", "writes_allowed"]


def test_views_are_point_in_time_and_reproducible_across_a_correction(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    row = connection.execute(
        "SELECT home_team_id,away_team_id,kickoff_at FROM football.product_fixtures "
        "WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()
    assert row is not None
    home, away, kickoff = row
    football_cutoff = kickoff + timedelta(days=7)
    before = connection.execute("SELECT clock_timestamp()").fetchone()
    assert before is not None
    first = load_qualified_facts(connection, home, away, football_cutoff, before[0])
    assert [(f.fixture_id, f.home_goals, f.away_goals) for f in first.facts] == [(fixture_id, 2, 1)]

    feed = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 0, 0))
    assert _sync(connection, tmp_path, feed)["official_results"]["applied"] == 1
    after = connection.execute("SELECT clock_timestamp()").fetchone()
    assert after is not None

    # The later knowledge cutoff sees the organizer's correction ...
    corrected = load_qualified_facts(connection, home, away, football_cutoff, after[0])
    assert [(f.home_goals, f.away_goals) for f in corrected.facts] == [(0, 0)]
    # ... while the earlier cutoff still yields the exact same facts and views.
    again = load_qualified_facts(connection, home, away, football_cutoff, before[0])
    assert again.sha256 == first.sha256
    for family in ("match_outcome", "goals", "team_elo"):
        assert (
            build_view(family, again).manifest["view_sha256"]
            == build_view(family, first).manifest["view_sha256"]
        )
        assert (
            build_view(family, corrected).manifest["view_sha256"]
            != build_view(family, first).manifest["view_sha256"]
        )
    # The bulk loader returns exactly the same fact sets, one eligibility pass per cutoff.
    many = load_qualified_facts_many(
        connection,
        [
            (home, away, football_cutoff, before[0]),
            (home, away, football_cutoff, after[0]),
            (home, away, kickoff, after[0]),
        ],
    )
    assert [m.sha256 for m in many] == [
        first.sha256,
        corrected.sha256,
        load_qualified_facts(connection, home, away, kickoff, after[0]).sha256,
    ]
    # A football cutoff at kickoff excludes the match itself.
    assert load_qualified_facts(connection, home, away, kickoff, after[0]).facts == ()
