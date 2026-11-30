"""Retiring redundant read reports keeps every served, first-published and cited report.

The operating database held one byte-identical copy per re-projection. The scheduled
report worker retires copies no reader can select in bounded, resumable batches, with
their projection work, after rolling the work's attempt counters up; work_metrics and
every reader see the same values.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from football.product.public_reports import run_pending_public_reports

from tests.integration.test_live_context import FIXTURE
from tests.integration.test_migration_20261130064337 import SCOPES, counts, publish_copy, seeded
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_public_reports import PREDICTION
from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261130063320"
AFTER = "20261130064337"


def step(c: psycopg.Connection[Any], limit: int) -> tuple[int, int, bool]:
    row = c.execute(
        "SELECT * FROM football.retire_redundant_read_reports_step(%s)", (limit,)
    ).fetchone()
    c.commit()
    assert row is not None
    return row


def reports(c: psycopg.Connection[Any]) -> dict[str, list[str]]:
    rows = c.execute(
        """SELECT report_kind,input_sha256 FROM football.product_read_reports
           ORDER BY report_kind,registered_at,input_sha256"""
    ).fetchall()
    found: dict[str, list[str]] = {}
    for kind, digest in rows:
        found.setdefault(kind, []).append(digest)
    return found


def served(c: psycopg.Connection[Any]) -> tuple[Any, ...]:
    """What readers select: newest report per scope, and the pinned comparison source."""
    rows = c.execute(
        """SELECT DISTINCT ON (report_kind,scope_id) report_kind,input_sha256
           FROM football.product_read_reports
           ORDER BY report_kind,scope_id,source_observed_at DESC,registered_at DESC,input_sha256"""
    ).fetchall()
    comparison = c.execute("SELECT football.public_comparison_source(%s)", (PREDICTION,)).fetchone()
    return tuple(rows), comparison


def metrics(c: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    return c.execute(
        """SELECT name,value FROM football.work_metrics
           WHERE work_type='READ_MODEL_PROJECTION' ORDER BY name"""
    ).fetchall()


def test_retirement_keeps_served_first_published_and_cited_reports() -> None:
    with isolated_database(BEFORE) as url:
        seeded(url)
        for commit in ("1", "2", "3"):
            for kind, scope in SCOPES:
                assert publish_copy(url, kind, scope, commit * 40) == "published"
        with psycopg.connect(url) as c:
            copies = reports(c)
            before, counters = served(c), metrics(c)
            assert counts(c) == (9, 9)
        assert [len(copies[kind]) for kind, _ in SCOPES] == [3, 3, 3]

        _migrate(url, "up-to", AFTER)
        with psycopg.connect(url) as c:
            # The migration itself retires nothing.
            assert counts(c) == (9, 9)
            # Evidence cites the middle performance copy.
            c.execute(
                "INSERT INTO football.read_report_retention_holds VALUES (%s,'cited in a test')",
                (copies["PERFORMANCE"][1],),
            )
            c.commit()
            # Batches of four resume from the stored cursor: 4 + 4 + 1 reports.
            steps = [step(c, 4) for _ in range(3)]
            assert [row[0] for row in steps] == [4, 4, 1]
            assert [row[2] for row in steps] == [False, False, True]
            assert sum(row[1] for row in steps) == 4
            # A completed pass rests instead of scanning again.
            assert step(c, 4) == (0, 0, True)

        with psycopg.connect(url) as c:
            assert reports(c) == {
                "COMPARISON": [copies["COMPARISON"][0], copies["COMPARISON"][2]],
                "CONTEXT": [copies["CONTEXT"][2]],
                "PERFORMANCE": copies["PERFORMANCE"][1:],
            }
            assert served(c) == before
            # Rolled-up counters keep every total; sums may differ only in rounding.
            assert [name for name, _ in metrics(c)] == [name for name, _ in counters]
            assert [value for _, value in metrics(c)] == pytest.approx(
                [value for _, value in counters]
            )
            assert counts(c) == (5, 5)
            orphaned = c.execute(
                """SELECT count(*) FROM football.work_items w
                   WHERE w.work_type='READ_MODEL_PROJECTION' AND NOT EXISTS (
                       SELECT 1 FROM football.product_read_reports r WHERE r.work_id=w.work_id)"""
            ).fetchone()
            assert orphaned == (0,)
            assert c.execute(
                "SELECT next_input,retired_total FROM football.read_report_retirement_state"
            ).fetchone() == ("", 4)
            # Idempotent: another full pass examines every report and retires none.
            again = c.execute(
                "SELECT * FROM football.retire_redundant_read_reports('',5000)"
            ).fetchone()
            assert again is not None and again[:2] == (5, 0)
            assert reports(c)["CONTEXT"] == [copies["CONTEXT"][2]]


def test_scheduled_report_worker_advances_the_retirement() -> None:
    with isolated_database(BEFORE) as url:
        seeded(url)
        for commit in ("1", "2"):
            assert publish_copy(url, "CONTEXT", FIXTURE, commit * 40) == "published"
        with psycopg.connect(url) as c:
            copies = reports(c)["CONTEXT"]
        _migrate(url, "up-to", AFTER)
        with psycopg.connect(url) as c:
            result = run_pending_public_reports(
                c, code_commit_sha="f" * 40, dependency_lock_sha256="d" * 64
            )
            retirement = result["read_report_retirement"]
            assert (retirement["retired"], retirement["pass_complete"]) == (1, True)
            assert reports(c)["CONTEXT"] == copies[1:]
