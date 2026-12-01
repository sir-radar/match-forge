"""Upgrade a populated external capture and keep its original fixture ownership."""

from datetime import UTC, datetime, timedelta

import psycopg

from tests.integration.test_external_contextual_matching import (
    COMPETITION,
    FIXTURE,
    KICKOFF,
    TWIN,
    add_twin,
    imported,
    pick,
)
from tests.integration.test_live_context import _seed_fixture
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261130145500"
VERSION = "20261201015741"


def test_existing_capture_and_identity_writes_continue_across_the_upgrade():
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as db:
            _seed_fixture(db)
            db.execute(
                "UPDATE football.product_fixtures SET identity_status='VERIFIED' "
                "WHERE fixture_id=%s",
                (FIXTURE,),
            )
        add_twin(url, identity="VERIFIED")
        first = imported(url, pick(), datetime.now(UTC) - timedelta(minutes=10))
        _migrate(url, "up-to", VERSION)
        second = imported(url, pick(source_page="https://example.test/second"), datetime.now(UTC))

        with psycopg.connect(url) as db:
            db.execute("SELECT football.authorize_worker_publication()")
            db.execute("DELETE FROM football.external_context_pending_days")
            db.execute(
                """INSERT INTO football.fixture_identity_resolutions (
                      canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                      resolution_status,selected_competition_id,resolution_reason,
                      evidence_json,evidence_sha256,resolution_version,created_at)
                   VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,
                           'Retained evidence identifies one occurrence','{}',%s,'test-upgrade',
                           clock_timestamp())""",
                (FIXTURE, TWIN, FIXTURE, COMPETITION, "f" * 64),
            )
            assert db.execute(
                "SELECT kickoff_day FROM football.external_context_pending_days"
            ).fetchall() == [(KICKOFF.date(),)]
            assert db.execute(
                "SELECT prediction_id FROM football.external_predictions ORDER BY prediction_id"
            ).fetchall() == [(value,) for value in sorted((first, second))]
        _migrate(url, "down-to", BEFORE)
        with psycopg.connect(url) as db:
            assert db.execute(
                "SELECT count(*) FROM football.fixture_identity_resolutions"
            ).fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM football.external_predictions").fetchone() == (
                2,
            )
