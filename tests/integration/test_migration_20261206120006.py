"""Resolve Duplicates claims its own lane; every other run keeps its lanes."""

from __future__ import annotations

import psycopg

from tests.integration.test_migration_20261205212225 import CASES as SCORE_CASES
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120005"
VERSION = "20261206120006"
CASES = (*SCORE_CASES, ("RESULT_RECOVERY", '{"duplicate_resolution_matchday":"2026-12-05"}'))


def _lanes(connection: psycopg.Connection[object]) -> list[list[str]]:
    return [
        connection.execute(
            "SELECT football.sync_run_lanes(%s, %s::jsonb)", (kind, parameters)
        ).fetchone()[0]  # type: ignore[index]
        for kind, parameters in CASES
    ]


def test_duplicate_resolution_lane() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        before = _lanes(connection)
        _migrate(url, "up-to", VERSION)
        after = _lanes(connection)
        assert before[-1] == ["RESULT_RECOVERY"]
        assert after[-1] == ["DUPLICATE_RESOLUTION"]
        assert "DUPLICATE_RESOLUTION" in after[2] and "DUPLICATE_RESOLUTION" in after[3]
        unchanged = [0, 1, 4, 5, 6]
        assert [after[i] for i in unchanged] == [before[i] for i in unchanged]

        _migrate(url, "down-to", PREVIOUS)
        assert _lanes(connection) == before
