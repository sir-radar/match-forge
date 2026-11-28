"""R04: official evidence replays without new facts, and basis and time gate authority.

Runs the real official-source sync, reconciliation and history triggers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from football.product import official_results
from psycopg import Connection

from tests.integration.test_migration_20261122024430 import (
    OPERATIONAL_KICKOFF,
    _feed,
    _outcomes,
    _scope,
    _state,
    _sync,
    writes_allowed,
)
from tests.integration.test_operational_provider_sync import (
    connection,
    seed_reviewed_operational_fixture,
)

__all__ = ["connection", "writes_allowed"]

FACT_TABLES = (
    "official_source_snapshots",
    "official_source_extractions",
    "official_result_decisions",
    "official_result_applications",
    "product_provider_fixture_observations",
    "product_team_match_history",
    "product_match_history_decisions",
)


def _facts(connection: Connection[Any]) -> dict[str, int]:
    counts = {}
    for table in FACT_TABLES:
        row = connection.execute(f"SELECT count(*) FROM football.{table}").fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


def _official(home_goals: int, away_goals: int, basis: str, kickoff: datetime) -> Any:
    return official_results.OfficialResult(
        key="k",
        record_key="r",
        day=kickoff.date(),
        kickoff_at=kickoff,
        precision="MINUTE",
        home="Operational Home",
        away="Operational Away",
        home_goals=home_goals,
        away_goals=away_goals,
        score_basis=basis,
        native_id="1",
    )


def test_replaying_the_same_official_bytes_adds_no_facts(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(connection, tmp_path)
    _scope(connection, fixture_id)
    raw = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 2, 1))
    first = _sync(connection, tmp_path, raw)
    assert first["official_results"]["outcomes"] == {"RECOVER": 1}
    accepted = _state(connection, fixture_id)
    before = _facts(connection)

    # The first replay confirms the applied result; later replays add nothing.
    _sync(connection, tmp_path, raw)
    assert _outcomes(connection) == ["RECOVER", "CONFIRMED"]
    confirmed = _facts(connection)
    assert confirmed == {**before, "official_result_decisions": 2}
    for _ in range(2):
        _sync(connection, tmp_path, raw)
    assert _facts(connection) == confirmed
    assert _state(connection, fixture_id) == accepted


def test_a_different_score_basis_is_a_different_fact_and_never_overwrites(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(connection, tmp_path)
    connection.execute(
        """UPDATE football.product_fixtures
              SET status='FINISHED', home_score=1, away_score=1,
                  result_score_basis='EXTRA_TIME'
            WHERE fixture_id=%s""",
        (fixture_id,),
    )
    served = _state(connection, fixture_id)
    with connection.transaction():
        decision = official_results.decide(
            connection,
            fixture_id,
            _official(1, 1, "REGULATION_90", OPERATIONAL_KICKOFF),
            datetime.now(UTC),
        )
    assert decision.outcome == "BASIS_MISMATCH"
    _scope(connection, fixture_id)
    _sync(
        connection,
        tmp_path,
        _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 1, 1)),
    )
    assert _state(connection, fixture_id) == served
    assert "BASIS_MISMATCH" in _outcomes(connection)


def test_an_open_fixture_inside_the_settle_window_is_never_recovered(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(connection, tmp_path)
    assert _state(connection, fixture_id)[0] == "LIVE"
    recent = datetime.now(UTC) - official_results.SETTLE_AFTER + timedelta(minutes=5)
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (recent, fixture_id),
    )
    with connection.transaction():
        early = official_results.decide(
            connection, fixture_id, _official(1, 0, "REGULATION_90", recent), datetime.now(UTC)
        )
        settled = official_results.decide(
            connection,
            fixture_id,
            _official(1, 0, "REGULATION_90", recent),
            datetime.now(UTC) + timedelta(minutes=10),
        )
    assert (early.outcome, settled.outcome) == ("NOT_APPLICABLE", "RECOVER")
