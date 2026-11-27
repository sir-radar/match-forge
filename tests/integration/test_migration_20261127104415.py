"""Official crosswalks qualify score history prospectively without bypassing identity holds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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


def test_official_history_qualification_preserves_old_reads_and_survives_requalification(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    history_query = """SELECT home_goals,away_goals
        FROM football.product_eligible_fixture_history_at(%s,%s::uuid[])"""
    before = connection.execute("SELECT clock_timestamp()").fetchone()
    assert before is not None
    baseline = connection.execute(history_query, (before[0], [fixture_id])).fetchall()
    assert baseline == [(2, 1)]

    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1))
    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 1

    connection.execute("SELECT football.record_product_history_decisions(%s)", ([fixture_id],))
    persisted = connection.execute("SELECT clock_timestamp()").fetchone()
    assert persisted is not None
    assert connection.execute(history_query, (persisted[0], [fixture_id])).fetchall() == [(3, 1)]
    assert connection.execute(history_query, (before[0], [fixture_id])).fetchall() == baseline
    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 0


def test_official_history_verifier_refuses_secondary_source(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    assert connection.execute(
        """SELECT football.official_history_identity_verified(
                   fixture_id,source_snapshot_id,kickoff_at,home_goals,away_goals)
             FROM football.product_team_match_history WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone() == (False,)
    assert connection.execute(
        """SELECT eligible FROM football.product_match_history_decisions
             WHERE fixture_id=%s ORDER BY decided_at DESC,decision_id DESC LIMIT 1""",
        (fixture_id,),
    ).fetchone() == (True,)
