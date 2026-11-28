"""R11: after a final, the database accepts only verified outcome changes, whoever writes."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest

from tests.integration.test_external_prediction_recovery import report_database, settle
from tests.integration.test_live_context import FIXTURE
from tests.integration.test_public_reports import PREDICTION

__all__ = ["report_database"]

NEXT_REVISION = """INSERT INTO football.external_prediction_result_revisions
SELECT (jsonb_populate_record(NULL::football.external_prediction_result_revisions,
    to_jsonb(r)||jsonb_build_object('result_revision_id',%(id)s::uuid,
        'revision_sequence',r.revision_sequence+1,
        'previous_result_revision_id',r.result_revision_id,
        'settlement_state',%(state)s::text,'settled_at',clock_timestamp()))).*
FROM football.external_prediction_result_revisions r
WHERE prediction_id=%(prediction)s ORDER BY revision_sequence DESC LIMIT 1"""


@pytest.mark.parametrize("state", ["VOID", "WON", "PENDING"])
def test_a_final_cannot_be_rewritten_by_a_direct_writer(report_database: str, state: str) -> None:
    with psycopg.connect(report_database) as connection:
        connection.execute(
            "UPDATE football.product_fixtures SET kickoff_at=clock_timestamp()-interval '2 days' "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        )
        connection.commit()
        assert settle(connection, limit=1) == 1
        final = connection.execute(
            """SELECT settlement_state,count(*) OVER ()
                 FROM football.external_prediction_result_revisions
                WHERE prediction_id=%s ORDER BY revision_sequence DESC LIMIT 1""",
            (PREDICTION,),
        ).fetchone()
        assert final is not None and final[0] == "WON"
        with pytest.raises(psycopg.Error), connection.transaction():
            connection.execute(
                NEXT_REVISION, {"id": uuid4(), "state": state, "prediction": PREDICTION}
            )
        after = connection.execute(
            "SELECT count(*) FROM football.external_prediction_result_revisions "
            "WHERE prediction_id=%s",
            (PREDICTION,),
        ).fetchone()
        assert after == (final[1],)
