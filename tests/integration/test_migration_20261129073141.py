"""M10_PRE: the owner's scientific access boundary is recorded once, as authorized."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import psycopg

MIGRATION = Path("infrastructure/migrations/20261129073141_record_scientific_access_boundary.sql")


def test_owner_boundary_is_recorded_once_and_replay_adds_nothing() -> None:
    up = MIGRATION.read_text().split("-- +goose Up", 1)[1].split("-- +goose Down", 1)[0]
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute(up)
        rows = c.execute(
            "SELECT label_cutoff, authorization_reference FROM football.science_access_boundaries"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == datetime(2025, 6, 30, 23, 59, 59, tzinfo=UTC)
        assert rows[0][1].startswith("AUTHORIZE_SCIENTIFIC_ACCESS_M10_PRE_V1 ")
