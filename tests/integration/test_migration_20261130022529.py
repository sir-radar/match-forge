"""Set-based Football-Data UK-time kickoff repair, superseding 20261129155821.

The original migration's history update ran the decision query once per row through
its trigger and was cancelled after 49 minutes of API downtime; the operating ledger
records it as superseded. This migration corrects each v1/v2 exact kickoff once,
records it in kickoff_zone_repairs, keeps the product-fixture triggers and appends the
same history decisions in batches. Where 20261129155821 itself ran (a database
restored from an older point), the lineage shows the correction and nothing shifts again.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from tests.integration.test_migration_20261129155821 import (
    BEFORE,
    _kickoffs,
    seed_v1_history,
)
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261130022529"
FIXED = datetime(2022, 3, 12, 14, tzinfo=UTC)
WRONG = datetime(2022, 3, 12, 13, tzinfo=UTC)
LATEST = """SELECT d.kickoff_at FROM football.product_match_history_decisions d
    JOIN football.product_team_match_history h USING (fixture_id)
    JOIN football.product_teams t ON t.team_id = h.home_team_id
    WHERE t.name = 'Roma Home' ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1"""


def _goose(url: str, *arguments: str) -> None:
    result = subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]


def _supersede(url: str) -> None:
    """The governed ledger step: 20261129155821 is recorded applied without running."""
    with psycopg.connect(url) as c:
        c.execute(
            "INSERT INTO public.goose_db_version (version_id, is_applied)"
            " VALUES (20261129155821, true)"
        )


def test_superseded_repair_corrects_once_with_lineage_and_queues(tmp_path: Path) -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            seed_v1_history(c, tmp_path)
            before = _kickoffs(c)
        # As on the operating database: applied through 20261129155700, then superseded.
        _goose(url, "up-to", "20261129155700")
        _supersede(url)
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            after = _kickoffs(c)
            assert after["Roma Home"] == (FIXED, FIXED)
            assert after["Lion Home"] == before["Lion Home"]
            assert after["Date Home"] == before["Date Home"]
            assert c.execute(
                "SELECT source_zone, wrong_kickoff, kickoff, product_fixture_corrected"
                " FROM football.kickoff_zone_repairs"
            ).fetchall() == [("Europe/Rome", WRONG, FIXED, True)]
            # Lineage: the batch appended a decision at the corrected kickoff.
            assert c.execute(LATEST).fetchone() == (FIXED,)
            # Downstream: journaled, queued for same-event reassessment, trigger restored.
            assert c.execute(
                "SELECT old_kickoff_at, new_kickoff_at FROM football.product_fixture_effects"
            ).fetchall() == [(WRONG, FIXED)]
            assert c.execute(
                "SELECT count(*) FROM football.fixture_same_event_pending"
            ).fetchone() == (1,)
            assert c.execute(
                "SELECT tgenabled FROM pg_trigger WHERE tgname = 'record_product_history_change'"
            ).fetchone() == ("O",)


def test_no_second_shift_where_the_original_migration_ran(tmp_path: Path) -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            seed_v1_history(c, tmp_path)
        _goose(url, "up-to", "20261129203735")  # 20261129155821 runs on the data
        with psycopg.connect(url) as c:
            assert _kickoffs(c)["Roma Home"] == (FIXED, FIXED)
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            assert _kickoffs(c)["Roma Home"] == (FIXED, FIXED)
            assert c.execute("SELECT count(*) FROM football.kickoff_zone_repairs").fetchone() == (
                0,
            )
