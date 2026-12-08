"""Fixture reference indexes (#883): built in the migration transaction, valid, and rolled back."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206150000"
VERSION = "20261206150001"
INDEXES = (
    "product_provider_mapping_decisions_candidate_fixture",
    "event_catalog_match",
    "team_elo_history_match",
    "post_match_evaluation_inputs_fixture",
)


def _valid(c: psycopg.Connection[object]) -> dict[str, bool]:
    return {
        str(name): bool(valid)
        for name, valid in c.execute(
            """SELECT c.relname,i.indisvalid FROM pg_index i
               JOIN pg_class c ON c.oid=i.indexrelid
               JOIN pg_namespace n ON n.oid=c.relnamespace
               WHERE n.nspname='football' AND c.relname=ANY(%s)""",
            (list(INDEXES),),
        )
    }


def test_reference_indexes_are_valid_rerunnable_and_rolled_back() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)
        assert _valid(c) == dict.fromkeys(INDEXES, True)
        _migrate(url, "down-to", PREVIOUS)
        assert _valid(c) == {}
        _migrate(url, "up-to", VERSION)
        assert _valid(c) == dict.fromkeys(INDEXES, True)
