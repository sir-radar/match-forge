"""External prediction date corrections and deletions overlay migration."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216202348"
VERSION = "20261216220338"


def test_external_prediction_date_corrections_and_deletions_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as conn:
        moved_id = str(uuid.uuid4())
        deleted_id = str(uuid.uuid4())
        conn.execute("SELECT football.authorize_worker_publication()")
        for pred_id, home in ((moved_id, "Arsenal"), (deleted_id, "Stale Team")):
            conn.execute(
                """
                INSERT INTO football.external_predictions (
                    prediction_id, revision_sha256, source_code, source_page,
                    prediction_date, original_date_text, collected_at,
                    competition_text, home_team_text, away_team_text,
                    market, selection, match_status, mapping_provenance
                ) VALUES (
                    %s, %s, 'r2bet', 'https://r2bet.com/',
                    '2026-12-15', '15th, Tue Dec 2026', '2026-12-15T10:00:00Z',
                    'Premier League', %s, 'Chelsea',
                    'RESULT_1X2', 'HOME_WIN', 'UNMATCHED', '{}'::jsonb
                )
                """,
                (pred_id, f"rev-{pred_id}", home),
            )

        _migrate(url, "up-to", VERSION)

        conn.execute(
            """
            INSERT INTO football.external_prediction_date_corrections (
                prediction_id, corrected_prediction_date, corrected_kickoff_at,
                corrected_timezone, reason, corrected_by
            ) VALUES (
                %s, '2026-12-16', '2026-12-16T20:00:00Z',
                'Europe/Berlin', 'Reconciled fixture date', 'test'
            )
            """,
            (moved_id,),
        )
        conn.execute(
            """
            INSERT INTO football.external_prediction_deletions (
                prediction_id, reason, deleted_by
            ) VALUES (%s, 'Verified non-existent fixture', 'test')
            """,
            (deleted_id,),
        )

        row = conn.execute(
            """
            SELECT prediction_date, source_kickoff_at, source_timezone
            FROM football.external_prediction_effective
            WHERE prediction_id = %s
            """,
            (moved_id,),
        ).fetchone()
        assert row == (
            date(2026, 12, 16),
            datetime(2026, 12, 16, 20, 0, tzinfo=UTC),
            "Europe/Berlin",
        )
        deleted_row = conn.execute(
            "SELECT 1 FROM football.external_prediction_current WHERE prediction_id = %s",
            (deleted_id,),
        ).fetchone()
        assert deleted_row is None
