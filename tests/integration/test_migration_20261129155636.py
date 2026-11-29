"""Competition source roles are sets: the per-match history append no longer grows them.

Before, every imported match appended its provider to product_competitions
source_roles, rewriting an ever larger toasted value (League One held 18,152 copies).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import psycopg
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_backfill import HistoricalBackfillStore

from tests.integration.test_migration_20261129155821 import (
    ACQUIRED,
    BEFORE,
    PATH,
    PAYLOAD,
    _goose,
    seed_v1_history,
)
from tests.integration.test_team_identity_correction import isolated_database

ROLES = "SELECT xmin::text, source_roles FROM football.product_competitions ORDER BY 1"
DUPLICATED = """SELECT count(*) FROM football.product_competitions, jsonb_each(source_roles) r
    WHERE jsonb_typeof(r.value) = 'array' AND jsonb_array_length(r.value) <> (
        SELECT count(DISTINCT e) FROM jsonb_array_elements(r.value) e)"""


def test_roles_become_distinct_and_the_repeated_append_writes_nothing(tmp_path: Path) -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            snapshot = seed_v1_history(c, tmp_path)
            assert c.execute(DUPLICATED).fetchone() != (0,)
        _goose(url, "up-to", "20261129155636")
        with psycopg.connect(url) as c:
            assert c.execute(DUPLICATED).fetchone() == (0,)
            before = c.execute(ROLES).fetchall()
            store = HistoricalBackfillStore(
                c, "football_data_uk", "Football-Data.co.uk", "test", data_root=tmp_path
            )
            # A new match in the same competition appends a role that is already present.
            match = parse_csv_resource(PAYLOAD, source_path=PATH, season="2021-2022")[0]
            fresh = dataclasses.replace(
                match,
                provider_match_id="fresh#1",
                home_team_id="Fresh Home",
                home_team_name="Fresh Home",
            )
            assert store.import_match(fresh, snapshot, ACQUIRED) == "inserted"
            c.commit()
            after = c.execute(ROLES).fetchall()
            assert c.execute(DUPLICATED).fetchone() == (0,)
            assert [r[1] for r in after] == [r[1] for r in before]
