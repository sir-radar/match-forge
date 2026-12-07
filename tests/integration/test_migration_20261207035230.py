"""Observations are indexed by provider competition and kickoff (#910)."""

from __future__ import annotations

import os

import psycopg


def test_observations_are_indexed_by_provider_competition_and_kickoff() -> None:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection:
        row = connection.execute(
            """SELECT indexdef FROM pg_indexes
               WHERE schemaname = 'football'
                 AND indexname = 'product_provider_fixture_competition_idx'"""
        ).fetchone()
    assert row is not None
    assert "(provider_code, provider_competition_id, kickoff_at)" in row[0]
    assert "provider_competition_id IS NOT NULL" in row[0]
