"""Reviewed provider-integrity holds take fixtures out of model input, idempotently."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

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

    assert holds.apply(connection, manifest, "test") == 1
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

    assert holds.apply(connection, manifest, "test") == 0
