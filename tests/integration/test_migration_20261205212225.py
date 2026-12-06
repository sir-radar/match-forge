"""A score refresh claims its own lane; every other run keeps its lanes."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261205180002"
VERSION = "20261205212225"
CASES = (
    ("RESULT_RECOVERY", "{}"),
    ("RESULT_RECOVERY", '{"score_refresh_matchday":"2026-11-29"}'),
    ("MANUAL_BACKUP", "{}"),
    ("STORAGE_LIFECYCLE", "{}"),
    ("EXTERNAL_PREDICTION_SETTLEMENT", '{"pending_only":true}'),
    ("OFFICIAL_SOURCES", '{"source":"x","official_scope":"y"}'),
    ("FOTMOB_SYNC", "{}"),
)


def _lanes(connection: psycopg.Connection[object]) -> list[list[str]]:
    return [
        connection.execute(
            "SELECT football.sync_run_lanes(%s, %s::jsonb)", (kind, parameters)
        ).fetchone()[0]  # type: ignore[index]
        for kind, parameters in CASES
    ]


def test_score_refresh_lane() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        before = _lanes(connection)
        _migrate(url, "up-to", VERSION)
        after = _lanes(connection)
        assert after[1] == ["SCORE_REFRESH"]
        assert "SCORE_REFRESH" in after[2] and "SCORE_REFRESH" in after[3]
        unchanged = [0, 4, 5, 6]
        assert [after[i] for i in unchanged] == [before[i] for i in unchanged]
        assert before[1] == ["RESULT_RECOVERY"]

        _migrate(url, "down-to", PREVIOUS)
        assert _lanes(connection) == before
