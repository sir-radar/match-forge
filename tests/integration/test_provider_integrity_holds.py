"""Reviewed provider-integrity holds take fixtures out of model input, idempotently."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.product import provider_integrity_holds as holds
from psycopg import Connection

from tests.integration.test_operational_provider_sync import _finished_with_history, connection

__all__ = ["connection"]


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
