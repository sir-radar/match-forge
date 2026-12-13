"""External match recovery state: one row per prediction, and no open case without a cause."""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
import pytest
from psycopg.errors import CheckViolation, ForeignKeyViolation, UniqueViolation

from tests.integration.test_external_contextual_matching import imported, pick
from tests.integration.test_team_identity_correction import isolated_database


def test_recovery_state_is_bounded_to_known_predictions_and_explained() -> None:
    with isolated_database() as url:
        prediction = imported(url, pick(), datetime(2029, 12, 31, tzinfo=UTC))
        with psycopg.connect(url, autocommit=True) as c:
            insert = (
                "INSERT INTO football.external_match_recovery(prediction_id,category,signature) "
                "VALUES (%s,%s,%s)"
            )
            with pytest.raises(ForeignKeyViolation):
                c.execute(insert, ("00000000-0000-0000-0000-000000000001", "MISSING", "a"))
            with pytest.raises(CheckViolation):
                c.execute(insert, (prediction, "OTHER", "a"))
            c.execute(insert, (prediction, "MISSING", "a"))
            with pytest.raises(UniqueViolation):
                c.execute(insert, (prediction, "MISSING", "a"))
            assert c.execute(
                "SELECT state,attempts,next_attempt_at<=clock_timestamp() "
                "FROM football.external_match_recovery"
            ).fetchone() == ("PENDING", 0, True)
            for claim in ("state='WAITING'", "state='HELD'", "attempts=-1", "detail='[]'"):
                with pytest.raises(CheckViolation):
                    c.execute(f"UPDATE football.external_match_recovery SET {claim}")  # noqa: S608
            c.execute("UPDATE football.external_match_recovery SET state='WAITING',cause='X'")


def test_unadmitted_observations_are_read_by_kickoff_through_the_index() -> None:
    with isolated_database() as url, psycopg.connect(url) as c:
        c.execute("SET enable_seqscan=off")
        plan = "\n".join(
            row[0]
            for row in c.execute(
                """EXPLAIN SELECT 1 FROM football.product_provider_fixture_observations o
                   WHERE o.canonical_fixture_id IS NULL
                     AND o.kickoff_at>=now() AND o.kickoff_at<now()+interval '1 day'"""
            )
        )
        assert "product_provider_fixture_observations_unadmitted_kickoff" in plan
