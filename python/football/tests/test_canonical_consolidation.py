"""Focused tests for canonical team/competition consolidation, safeguards, and Opta loaders."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, date, datetime
from uuid import uuid4

import psycopg
import pytest
from football.forecasting.opta_strength_features import (
    load_opta_club_observations,
    load_opta_league_observations,
)
from football.identity.resolver import IdentityResolver
from football.product.canonical_consolidation import (
    ConsolidationCandidate,
    _safe_affix_group,
    consolidate_candidates,
)


def _connect():
    url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("Neither TEST_DATABASE_URL nor DATABASE_URL is set")
    return psycopg.connect(url)


def test_safe_affix_group_rejects_conflicting_club_prefixes_and_years() -> None:
    sc_bastia = (uuid4(), "club", "SC Bastia", "France", None, 10, 1, [], "France")
    ca_bastia = (uuid4(), "club", "CA Bastia", "France", None, 5, 1, [], "France")
    assert _safe_affix_group([sc_bastia, ca_bastia]) is False

    como = (uuid4(), "club", "Como", "Italy", None, 10, 1, [], "Italy")
    como_1907 = (uuid4(), "club", "Como 1907", "Italy", None, 5, 1, [], "Italy")
    assert _safe_affix_group([como, como_1907]) is True


def test_opta_loaders_exclude_unmatched_and_ambiguous_even_with_stale_id() -> None:
    """Forecasting loaders must filter mapping_status = 'MATCHED' strictly."""
    sha = hashlib.sha256(b"loader-guard-test").hexdigest()
    team_id = uuid4()
    comp_id = uuid4()

    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def __init__(self, expected_substr: str, rows):
            self.expected_substr = expected_substr
            self.rows = rows
            self.last_sql = ""

        def execute(self, sql: str, params=None):
            self.last_sql = sql
            assert "mapping_status = 'MATCHED'" in sql
            return _FakeCursor(self.rows)

    club_conn = _FakeConn(
        "opta_men_club_rankings",
        [(team_id, date(2026, 12, 17), datetime.now(UTC), datetime.now(UTC), 91.5, 12)],
    )
    clubs = load_opta_club_observations(club_conn, gender="MEN")
    assert team_id in clubs
    assert clubs[team_id][0].overall_rating == 91.5

    league_conn = _FakeConn(
        "opta_women_league_rankings",
        [
            (
                comp_id,
                date(2026, 12, 17),
                datetime.now(UTC),
                datetime.now(UTC),
                84.2,
                88.0,
                90.1,
                1,
                12,
                "source_reported",
            )
        ],
    )
    leagues = load_opta_league_observations(league_conn, gender="WOMEN")
    assert comp_id in leagues
    assert leagues[comp_id][0].average_rating == 84.2
    _ = sha


def test_worktree_consolidation_safeguards_and_resolver_roundtrip() -> None:
    """Verify consolidation invariants, audit table, and IdentityResolver against DB."""
    with _connect() as conn:
        has_table = conn.execute(
            "SELECT to_regclass('football.canonical_identity_consolidations') IS NOT NULL"
        ).fetchone()
        if not has_table or not has_table[0]:
            pytest.skip("canonical_identity_consolidations not present in target DB")

        # 1. Verify no self-referential fixtures exist
        self_play = conn.execute(
            "SELECT count(*) FROM football.product_fixtures WHERE home_team_id = away_team_id"
        ).fetchone()[0]
        assert self_play == 0

        # 2. Verify Arsenal Belarus and Barcelona Ecuador remain distinct if present
        arsenal_belarus = conn.execute(
            """
            SELECT count(*) FROM football.product_teams
            WHERE name = 'Arsenal' AND COALESCE(origin_country, country) = 'Belarus'
            """
        ).fetchone()[0]
        barcelona_ecuador = conn.execute(
            """
            SELECT count(*) FROM football.product_teams
            WHERE name = 'Barcelona' AND COALESCE(origin_country, country) = 'Ecuador'
            """
        ).fetchone()[0]
        if arsenal_belarus > 0:
            assert arsenal_belarus == 1
        if barcelona_ecuador > 0:
            assert barcelona_ecuador == 1

        # 3. Verify IdentityResolver resolves any consolidated deleted ID to its survivor
        sample = conn.execute(
            """
            SELECT entity_type, deleted_canonical_id, surviving_canonical_id
            FROM football.canonical_identity_consolidations
            LIMIT 2
            """
        ).fetchall()
        resolver = IdentityResolver(conn)
        for etype, deleted_id, survivor_id in sample:
            if etype == "TEAM":
                assert resolver.team(deleted_id) == survivor_id
            else:
                assert resolver.competition(deleted_id) == survivor_id


def test_consolidation_idempotent_on_already_consolidated_ids() -> None:
    with _connect() as conn:
        has_table = conn.execute(
            "SELECT to_regclass('football.canonical_identity_consolidations') IS NOT NULL"
        ).fetchone()
        if not has_table or not has_table[0]:
            pytest.skip("canonical_identity_consolidations not present in target DB")
        row = conn.execute(
            """
            SELECT deleted_canonical_id, surviving_canonical_id
            FROM football.canonical_identity_consolidations
            WHERE entity_type = 'TEAM'
            LIMIT 1
            """
        ).fetchone()
        if not row:
            pytest.skip("No consolidated team rows yet")
        cand = ConsolidationCandidate(
            entity_type="TEAM",
            deleted_canonical_id=row[0],
            surviving_canonical_id=row[1],
            reason="IDEMPOTENCY_TEST",
            evidence={},
        )
        summary = consolidate_candidates(conn, [cand], entity_type="TEAM", batch_size=10)
        assert summary.consolidated == 0
        assert summary.skipped_already_done == 1
        assert summary.failed == 0


def test_consolidate_candidates_max_entities_bounds_dry_run_and_pending_remaining() -> None:
    cands = [
        ConsolidationCandidate(
            entity_type="TEAM",
            deleted_canonical_id=uuid4(),
            surviving_canonical_id=uuid4(),
            reason="BOUND_TEST",
            evidence={},
        )
        for _ in range(3)
    ]
    with _connect() as conn:
        has_table = conn.execute(
            "SELECT to_regclass('football.canonical_identity_consolidations') IS NOT NULL"
        ).fetchone()
        if not has_table or not has_table[0]:
            pytest.skip("canonical_identity_consolidations not present in target DB")
        summary = consolidate_candidates(
            conn, cands, entity_type="TEAM", max_entities=1, dry_run=True
        )
        assert summary.candidates_total == 3
        assert summary.pending_remaining == 3
