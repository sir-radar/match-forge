"""Collection publication accounting and capture evidence (migration 20261121032855)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from football.product.external_predictions import retain_predictions
from psycopg.types.json import Jsonb

from tests.integration.test_external_prediction_recovery import report_database, selection
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

__all__ = ["report_database"]

ATTEMPT = """INSERT INTO football.external_prediction_collection_attempts
    (attempt_id,source_code,prediction_date,source_page,status,attempted,parsed)
    VALUES (%s,'manual_import',current_date,'https://example.test','OK',true,1)"""


def test_existing_attempts_keep_their_rows_and_previous_build_inserts_still_work():
    with isolated_database("20261118231118") as url:
        before = uuid4()
        with psycopg.connect(url) as c:
            c.execute(ATTEMPT, (before,))
        _migrate(url, "up-to", "20261121032855")
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT publication,operational_error FROM "
                "football.external_prediction_collection_attempts WHERE attempt_id=%s",
                (before,),
            ).fetchone() == (None, False)
            # The previous build omits both new columns.
            after = uuid4()
            c.execute(ATTEMPT, (after,))
            assert c.execute(
                "SELECT operational_error FROM football.external_prediction_collection_attempts "
                "WHERE attempt_id=%s",
                (after,),
            ).fetchone() == (False,)


def test_publication_must_be_a_json_object(report_database):
    insert = """INSERT INTO football.external_prediction_collection_attempts
        (source_code,prediction_date,source_page,status,attempted,parsed,publication)
        VALUES ('manual_import',current_date,'https://example.test','OK',true,1,%s)"""
    with psycopg.connect(report_database) as c:
        c.execute(insert, (Jsonb({"inserted": 1}),))
        c.execute(insert, (None,))
        c.commit()
        for value in ([1], "text", 1):
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute(insert, (Jsonb(value),))
            c.rollback()


def test_capture_evidence_is_append_only_and_tied_to_its_attempt(report_database):
    attempt = uuid4()
    with psycopg.connect(report_database) as c:
        c.execute(ATTEMPT, (attempt,))
        retain_predictions(
            c,
            (selection(),),
            source_code="manual_import",
            collected_at=datetime.now(UTC),
            collection_attempt_id=attempt,
        )
        assert c.execute(
            "SELECT count(*) FROM football.external_prediction_capture_evidence "
            "WHERE collection_attempt_id=%s",
            (attempt,),
        ).fetchone() == (1,)
        for statement in (
            "UPDATE football.external_prediction_capture_evidence SET original_selection='x'",
            "DELETE FROM football.external_prediction_capture_evidence",
            "TRUNCATE football.external_prediction_capture_evidence",
        ):
            with pytest.raises(psycopg.Error):
                c.execute(statement)
            c.rollback()
