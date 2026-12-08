"""Archival fixture identity (#883): evidence guards replace the ten foreign keys,
keep their rule for new rows, and the migration rolls back to NOT VALID keys."""

from __future__ import annotations

from uuid import UUID

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206150001"
VERSION = "20261206150002"
KEYS = (
    "product_provider_mapping_decisions_candidate_fixture_id_fkey",
    "fixture_statistic_observations_fixture_id_fkey",
    "fixture_statistic_decisions_fixture_id_fkey",
    "official_result_decisions_fixture_id_fkey",
    "product_result_review_cases_fixture_id_fkey",
    "product_context_snapshots_fixture_id_fkey",
    "product_forecasts_fixture_id_fkey",
    "external_predictions_fixture_id_fkey",
    "external_prediction_bindings_fixture_id_fkey",
    "external_prediction_context_matches_fixture_id_fkey",
)
COMPETITION, SEASON, LIVE, GONE = (UUID(int=n) for n in range(91500, 91504))


def _keys(c: psycopg.Connection[object]) -> dict[str, bool]:
    return {
        str(name): bool(valid)
        for name, valid in c.execute(
            "SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(%s)",
            (list(KEYS),),
        )
    }


def test_guards_replace_the_keys_and_roll_back() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        assert _keys(c) == dict.fromkeys(KEYS, True)
        _migrate(url, "up-to", VERSION)
        assert _keys(c) == {}
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, COMPETITION)
        )
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (LIVE, COMPETITION, SEASON),
        )
        c.execute(
            "INSERT INTO football.product_result_review_cases (fixture_id) VALUES (%s)", (LIVE,)
        )
        with pytest.raises(psycopg.errors.ForeignKeyViolation, match="not a live fixture"):
            c.execute(
                "INSERT INTO football.product_result_review_cases (fixture_id) VALUES (%s)", (GONE,)
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation, match="no tombstone"):
            c.execute("DELETE FROM football.matches WHERE id=%s", (LIVE,))
        _migrate(url, "down-to", PREVIOUS)
        assert _keys(c) == dict.fromkeys(KEYS, False)
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute(
                "INSERT INTO football.product_result_review_cases (fixture_id) VALUES (%s)", (GONE,)
            )
