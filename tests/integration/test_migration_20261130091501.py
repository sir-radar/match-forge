"""The competition redirect ledger: every competition is its own root until redirected.

The migration adds an empty ledger, product_competition_root returns the
competition itself, a redirect to an unverified root is refused, and the down
migration runs while the ledger is empty.
"""

from __future__ import annotations

import subprocess
from uuid import UUID

import psycopg
import pytest
from psycopg.errors import RaiseException

from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261130083218"
VERSION = "20261130091501"
VERIFIED, PROVISIONAL = UUID(int=7400), UUID(int=7401)


def _goose(url: str, *arguments: str) -> None:
    subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        check=True,
        capture_output=True,
        timeout=120,
    )


def test_roots_default_to_the_competition_and_unverified_roots_are_refused() -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            for competition, status in ((VERIFIED, "VERIFIED"), (PROVISIONAL, "PROVISIONAL")):
                c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
                c.execute(
                    """INSERT INTO football.product_competitions (competition_id,name,country,
                           continent,competition_type,season_label,availability_status,
                           source_roles,updated_at,metadata_status)
                       VALUES (%s,'League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                               '{}'::jsonb,now(),%s)""",
                    (competition, status),
                )
            c.commit()
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT football.product_competition_root(%s)", (PROVISIONAL,)
            ).fetchone() == (PROVISIONAL,)
            with pytest.raises(RaiseException, match="verified product competition"):
                c.execute(
                    "SELECT football.record_competition_redirect(%s,%s,"
                    "'crosswalk_successor_v1','{}'::jsonb,repeat('0',64))",
                    (VERIFIED, PROVISIONAL),
                )
            c.rollback()
        _goose(url, "down-to", BEFORE)
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT to_regclass('football.competition_identity_redirects')"
            ).fetchone() == (None,)
