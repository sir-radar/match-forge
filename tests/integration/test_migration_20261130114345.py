"""The competition rehoming journal starts empty and nothing is retired.

The migration moves no row: the journal and retirement record are empty, no
competition is retired, and the down migration runs while the journal is empty.
"""

from __future__ import annotations

import subprocess
from uuid import UUID

import psycopg

from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261130091501"
VERSION = "20261130114345"


def _goose(url: str, *arguments: str) -> None:
    subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        check=True,
        capture_output=True,
        timeout=120,
    )


def test_the_rehoming_journal_starts_empty_and_rolls_back() -> None:
    with isolated_database(BEFORE) as url:
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            assert c.execute(
                """SELECT (SELECT count(*) FROM football.competition_fixture_moves),
                          (SELECT count(*) FROM football.competition_retirements),
                          football.product_competition_retired(%s)""",
                (UUID(int=1),),
            ).fetchone() == (0, 0, False)
        _goose(url, "down-to", BEFORE)
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT to_regclass('football.competition_fixture_moves')"
            ).fetchone() == (None,)
