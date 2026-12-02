"""Upgrade the accepted-settlement lookup without changing existing revisions."""

from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from tests.integration.test_live_context import FIXTURE
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_public_reports import PREDICTION, seed_report_sources
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261202172513"
VERSION = "20261202230949"


def test_legacy_settlement_writes_and_retained_evidence_survive_upgrade() -> None:
    legacy_evidence = {"fixture_association": "VERIFIED_CANONICAL"}
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as connection:
            seed_report_sources(connection)
            prediction_before = connection.execute(
                "SELECT to_jsonb(p) FROM football.external_predictions p WHERE prediction_id=%s",
                (PREDICTION,),
            ).fetchone()
        _migrate(url, "up-to", VERSION)
        with psycopg.connect(url) as connection:
            accepted = connection.execute(
                """INSERT INTO football.external_prediction_result_revisions
                   (prediction_id,semantic_sha256,settlement_state,fixture_status,home_score,
                    away_score,score_basis,evidence,settled_at,revision_sequence)
                   VALUES (%s,repeat('9',64),'WON','FINISHED',2,1,'REGULATION_90',%s,now(),1)
                   RETURNING result_revision_id,evidence""",
                (PREDICTION, Jsonb(legacy_evidence)),
            ).fetchone()
            assert accepted is not None and accepted[1] == legacy_evidence
            assert connection.execute(
                """SELECT football.external_settlement_accepted_fixture(
                       r.prediction_id,r.evidence,r.settled_at,p.fixture_id)
                   FROM football.external_prediction_accepted_results r
                   JOIN football.external_predictions p USING (prediction_id)
                   WHERE r.prediction_id=%s""",
                (PREDICTION,),
            ).fetchone() == (str(FIXTURE),)
            assert connection.execute(
                """SELECT football.external_settlement_accepted_fixture(%s,%s,now(),%s)""",
                (PREDICTION, Jsonb({"context_match_id": str(UUID(int=1))}), FIXTURE),
            ).fetchone() == (None,)
            assert connection.execute(
                "SELECT football.external_settlement_accepted_fixture(%s,%s,now(),%s)",
                (PREDICTION, Jsonb({"binding_id": str(UUID(int=1))}), FIXTURE),
            ).fetchone() == (None,)
            assert connection.execute(
                "SELECT football.external_settlement_accepted_fixture(%s,%s,now(),%s)",
                (
                    PREDICTION,
                    Jsonb(
                        {
                            "fixture_association": "VERIFIED_PROVIDER_ONLY",
                            "result_fixture_id": str(FIXTURE),
                        }
                    ),
                    FIXTURE,
                ),
            ).fetchone() == (None,)
        _migrate(url, "down-to", PREVIOUS)
        with psycopg.connect(url) as connection:
            assert (
                connection.execute(
                    "SELECT to_jsonb(p) FROM football.external_predictions p "
                    "WHERE prediction_id=%s",
                    (PREDICTION,),
                ).fetchone()
                == prediction_before
            )
            assert (
                connection.execute(
                    "SELECT result_revision_id,evidence "
                    "FROM football.external_prediction_accepted_results WHERE prediction_id=%s",
                    (PREDICTION,),
                ).fetchone()
                == accepted
            )
