"""Competition-scoped fixture integrity controls claim per-competition lanes."""

from __future__ import annotations

import psycopg

from tests.integration.test_migration_20261206120006 import CASES as DUPLICATE_CASES
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261209174737"
VERSION = "20261210004706"
COMP_A = "11111111-1111-4111-8111-111111111111"
COMP_B = "22222222-2222-4222-8222-222222222222"
CASES = (
    *DUPLICATE_CASES,
    ("RESULT_RECOVERY", f'{{"score_refresh_matchday":"2026-12-05","competition_id":"{COMP_A}"}}'),
    (
        "RESULT_RECOVERY",
        f'{{"duplicate_resolution_matchday":"2026-12-05","competition_id":"{COMP_A}"}}',
    ),
    (
        "RESULT_RECOVERY",
        f'{{"duplicate_resolution_matchday":"2026-12-05","date_correction_matchday":"2026-12-05","competition_id":"{COMP_B}"}}',
    ),
)


def _lanes(connection: psycopg.Connection[object]) -> list[list[str]]:
    return [
        connection.execute(
            "SELECT football.sync_run_lanes(%s, %s::jsonb)", (kind, parameters)
        ).fetchone()[0]  # type: ignore[index]
        for kind, parameters in CASES
    ]


def test_competition_scoped_integrity_lanes() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        before = _lanes(connection)
        _migrate(url, "up-to", VERSION)
        after = _lanes(connection)
        assert after[: len(DUPLICATE_CASES)] == before[: len(DUPLICATE_CASES)]
        assert after[-3] == [f"SCORE_REFRESH:{COMP_A}"]
        assert after[-2] == [f"DUPLICATE_RESOLUTION:{COMP_A}"]
        assert after[-1] == [f"DUPLICATE_RESOLUTION:{COMP_B}"]
        assert after[-2] != after[-1]

        _migrate(url, "down-to", PREVIOUS)
        assert _lanes(connection) == before
