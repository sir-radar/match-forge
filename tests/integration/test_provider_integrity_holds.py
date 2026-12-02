"""Reviewed provider-integrity holds take fixtures out of model input, idempotently."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.product import provider_integrity_holds as holds
from football.product.historical_backfill import HistoricalBackfillStore, HistoricalMatch
from football.product.identity_admission import admit_provider_mappings
from psycopg import Connection

from scripts import release_operations as operations
from tests.integration.historical_source_fixture import test_snapshot as _test_snapshot
from tests.integration.test_operational_provider_sync import _finished_with_history, connection

__all__ = ["connection"]

_PAIRS = (("Holds Verified FC", "Holds Rival FC"), ("Holds Unverified FC", "Holds Other FC"))


def _manifest(tmp_path: Path, *fixture_ids: str) -> dict[str, Any]:
    path = tmp_path / "holds.json"
    path.write_text(
        json.dumps(
            {
                "name": "test-holds-v1",
                "owner_directive": "TEST",
                "categories": {"CONFIRMED_CORRUPT_SCORE": "test"},
                "hold_columns": ["fixture_id", "categories", "evidence_fixture"],
                "holds": [[f, "CONFIRMED_CORRUPT_SCORE", None] for f in fixture_ids],
            }
        )
    )
    return holds.load_manifest(path)


def test_hold_removes_fixture_from_model_input_and_reruns_safely(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    manifest = _manifest(tmp_path, str(fixture_id), str(uuid4()))
    assert holds.preview(connection, manifest) == {
        "fixtures": 2,
        "with_history": 1,
        "held": 0,
        "eligible": 1,
    }

    assert holds.apply(connection, manifest, "test").opened == 1
    assert holds.preview(connection, manifest) == {
        "fixtures": 2,
        "with_history": 1,
        "held": 1,
        "eligible": 0,
    }
    latest = connection.execute(
        """SELECT eligible, reason FROM football.product_match_history_decisions
            WHERE fixture_id=%s ORDER BY decided_at DESC, decision_id DESC LIMIT 1""",
        (fixture_id,),
    ).fetchone()
    assert latest == (False, "result quarantine")
    evidence = connection.execute(
        """SELECT evidence ->> 'manifest' FROM football.product_result_quarantines
            WHERE fixture_id=%s AND reason='OPERATOR_HOLD'""",
        (fixture_id,),
    ).fetchone()
    assert evidence == ("test-holds-v1",)

    assert holds.apply(connection, manifest, "test").opened == 0


def test_hold_waits_out_a_live_writer_and_resumes(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 55P03 of 2 December 2026: a live writer held a lock past the batch's bound.

    In production that was the identity admission fence; this transaction already
    holds the fence from seeding, so another session blocks the quarantine table.
    """
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    missing = str(uuid4())
    manifest = _manifest(tmp_path, missing, str(fixture_id))
    monkeypatch.setattr(holds, "LOCK_TIMEOUT", "200ms")
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], options="-c lock_timeout=2s") as writer:
        writer.execute("LOCK TABLE football.product_result_quarantines IN SHARE MODE")
        # The writer finishes while the hold batch backs off.
        run = holds.apply(connection, manifest, "test", batch=1, sleep=lambda _: writer.rollback())
    assert run == holds.HoldRun(1, 2, True, 1, 1)
    assert holds.preview(connection, manifest)["held"] == 1

    # A deadline stops before the next batch; the rerun opens nothing twice.
    stopped = holds.apply(connection, manifest, "test", deadline=0.0, clock=lambda: 0.0)
    assert stopped == holds.HoldRun(0, 0, False, 0, holds.BATCH)
    assert holds.apply(connection, manifest, "test").opened == 0


def _openfootball_history(connection: Connection[Any], tmp_path: Path) -> list[str]:
    """Two admitted OpenFootball history rows, both eligible for model input."""
    acquired = datetime(2026, 9, 30, tzinfo=UTC)
    store = HistoricalBackfillStore(connection, "openfootball", "OpenFootball", "holds-test-v1")
    snapshot = _test_snapshot(
        store,
        tmp_path,
        source_identity="test/provider-holds",
        source_revision="e" * 40,
        acquired_at=acquired,
        manifest_path="2026/holds.1.json",
        payload=json.dumps(
            {
                "matches": [
                    {"date": "2026-08-01", "team1": home, "team2": away, "score": {"ft": [2, 1]}}
                    for home, away in _PAIRS
                ]
            }
        ).encode(),
    )
    for index, (home, away) in enumerate(_PAIRS):
        match = HistoricalMatch(
            provider_match_id=f"2026/holds.1.json#{index + 1}",
            provider_competition_id="holds.1",
            competition_name="Provider Holds Test League",
            country="World",
            division=1,
            season="2026",
            home_team_id=home,
            home_team_name=home,
            away_team_id=away,
            away_team_name=away,
            kickoff_at=datetime(2026, 8, 1, 12, tzinfo=UTC) + timedelta(hours=index),
            kickoff_precision="EXACT",
            home_goals=2,
            away_goals=1,
            source_path="2026/holds.1.json",
        )
        assert store.import_match(match, snapshot, acquired) == "inserted"
    admit_provider_mappings(connection, tmp_path, "openfootball")
    rows = connection.execute(
        """SELECT m.match_id::text FROM football.match_provider_mappings m
             JOIN football.providers p ON p.id = m.provider_id
            WHERE p.code = 'openfootball' AND m.provider_match_id LIKE '2026/holds.1.json#%%'
            ORDER BY m.provider_match_id"""
    ).fetchall()
    return [row[0] for row in rows]


def _eligible_at(connection: Connection[Any], at: datetime, fixture_ids: list[str]) -> set[str]:
    rows = connection.execute(
        """SELECT fixture_id::text FROM football.product_eligible_history_at(%s)
            WHERE fixture_id = ANY(%s::uuid[]) AND source_provider_code = 'openfootball'""",
        (at, fixture_ids),
    ).fetchall()
    return {row[0] for row in rows}


def _clock(connection: Connection[Any]) -> datetime:
    row = connection.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def _decisions(connection: Connection[Any], fixture_id: str) -> int:
    row = connection.execute(
        "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id = %s",
        (fixture_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_declared_manifest_holds_unverified_rows_and_keeps_verified_and_earlier_knowledge(
    connection: Connection[Any], tmp_path: Path
) -> None:
    verified, unverified = _openfootball_history(connection, tmp_path)
    before = _clock(connection)
    assert _eligible_at(connection, before, [verified, unverified]) == {verified, unverified}
    verified_decisions = _decisions(connection, verified)

    declared = tmp_path / operations.provider_hold_manifest({"id": "test-holds-v2"})
    declared.parent.mkdir(parents=True)
    declared.write_text(
        json.dumps(
            {
                "name": "test-holds-v2",
                "owner_directive": "TEST",
                "categories": {"UNCORROBORATED": "test"},
                "hold_columns": ["fixture_id", "categories", "evidence_fixture", "detail"],
                "holds": [[unverified, "UNCORROBORATED", None, "no independent record"]],
            }
        )
    )
    manifest = holds.load_manifest(declared)
    assert holds.apply(connection, manifest, "test").opened == 1

    now = _clock(connection)
    assert _eligible_at(connection, now, [verified, unverified]) == {verified}
    assert holds.preview(connection, manifest) == {
        "fixtures": 1,
        "with_history": 1,
        "held": 1,
        "eligible": 0,
    }
    # The unlisted (verified) row gets no new decision; earlier knowledge is unchanged.
    assert _decisions(connection, verified) == verified_decisions
    assert _eligible_at(connection, before, [verified, unverified]) == {verified, unverified}
    assert holds.apply(connection, manifest, "test").opened == 0
