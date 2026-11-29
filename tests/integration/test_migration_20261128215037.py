"""M15: the science access boundary starts empty, refuses every call and never changes."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
import pytest

CALL = "SELECT * FROM football.science_qualified_history(%s, %s, %s::timestamptz, %s::timestamptz)"
TEAMS = ("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002")


def test_boundary_is_empty_refusing_append_only_and_not_public() -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        # The only boundary is the owner's M10_PRE authorization (migration 20261129073141).
        assert c.execute(
            "SELECT label_cutoff, authorization_reference FROM football.science_access_boundaries"
        ).fetchall() == [
            (
                datetime(2025, 6, 30, 23, 59, 59, tzinfo=UTC),
                "AUTHORIZE_SCIENTIFIC_ACCESS_M10_PRE_V1 "
                "docs/evidence/owner-decision-scientific-access-2026-11-29.json",
            )
        ]
        assert c.execute(
            """SELECT has_function_privilege('public',
                   'football.science_qualified_history(uuid,uuid,timestamptz,timestamptz)',
                   'EXECUTE')"""
        ).fetchone() == (False,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            c.execute(CALL, (*TEAMS, "2030-01-01Z", "2030-01-01Z"))
        c.execute(
            """INSERT INTO football.science_access_boundaries (label_cutoff,authorization_reference)
               VALUES ('2030-01-01Z','test')"""
        )
        assert c.execute(CALL, (*TEAMS, "2029-12-01Z", "2029-12-01Z")).fetchall() == []
        for cutoffs in (("2030-02-01Z", "2030-02-01Z"), ("2029-12-02Z", "2029-12-01Z")):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(CALL, (*TEAMS, *cutoffs))
        for statement in (
            "UPDATE football.science_access_boundaries SET label_cutoff='2031-01-01Z'",
            "DELETE FROM football.science_access_boundaries",
            "TRUNCATE football.science_access_boundaries",
        ):
            # The immutability trigger refuses, or (TRUNCATE) the reservations foreign key.
            refused = (psycopg.errors.RaiseException, psycopg.errors.FeatureNotSupported)
            with pytest.raises(refused), c.transaction():
                c.execute(statement)
