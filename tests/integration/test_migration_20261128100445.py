"""R11: issued forecasts keep their cutoff order and cannot be truncated away."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest

from tests.integration.test_external_prediction_recovery import report_database
from tests.integration.test_live_context import KICKOFF

__all__ = ["report_database"]

COPY = """INSERT INTO football.product_forecasts
SELECT (jsonb_populate_record(NULL::football.product_forecasts,to_jsonb(f)||
    jsonb_build_object('forecast_id',%(id)s::uuid,'semantic_sha256',%(h)s::text,
        'payload_sha256',%(h)s::text,'predictive_input_snapshot_sha256',%(h)s::text,
        'created_at',%(created)s::timestamptz,'football_cutoff',%(football)s::timestamptz,
        'knowledge_cutoff',%(knowledge)s::timestamptz))).*
FROM football.product_forecasts f ORDER BY created_at LIMIT 1"""


def _copy(connection: psycopg.Connection, created, football, knowledge) -> None:  # type: ignore[type-arg]
    identity = uuid4()
    connection.execute(
        COPY,
        {
            "id": identity,
            "h": identity.hex * 2,
            "created": created,
            "football": football,
            "knowledge": knowledge,
        },
    )


def test_forecast_cutoffs_must_precede_issue_and_issued_forecasts_survive(
    report_database: str,
) -> None:
    issued = KICKOFF - timedelta(hours=3)
    with psycopg.connect(report_database) as connection:
        before = connection.execute("SELECT count(*) FROM football.product_forecasts").fetchone()
        for football, knowledge in (
            (issued - timedelta(hours=1), issued + timedelta(minutes=1)),
            (issued, issued - timedelta(minutes=1)),
        ):
            with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
                _copy(connection, issued, football, knowledge)
        with connection.transaction():
            _copy(connection, issued, issued - timedelta(hours=1), issued - timedelta(minutes=5))
        # Commit the copy so its deferred dependents check runs before the TRUNCATE.
        connection.commit()
        with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
            connection.execute("TRUNCATE football.product_forecasts CASCADE")
        after = connection.execute("SELECT count(*) FROM football.product_forecasts").fetchone()
        assert after is not None and before is not None and after[0] == before[0] + 1
