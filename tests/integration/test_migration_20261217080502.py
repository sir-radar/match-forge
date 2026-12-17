"""External prediction day-scoped dismissal and restoration overlay migration."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261217015006"
VERSION = "20261217080502"


def test_external_prediction_day_dismissals_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as conn:
        pred_a = str(uuid.uuid4())
        pred_b = str(uuid.uuid4())
        conn.execute("SELECT football.authorize_worker_publication()")
        for pred_id, source_code in ((pred_a, "statarea"), (pred_b, "eaglepredict")):
            conn.execute(
                """
                INSERT INTO football.external_predictions (
                    prediction_id, revision_sha256, source_code, source_page,
                    prediction_date, original_date_text, collected_at,
                    competition_text, home_team_text, away_team_text,
                    market, selection, match_status, mapping_provenance
                ) VALUES (
                    %s, %s, %s, 'https://example.com/',
                    '2026-12-17', '2026-12-17', '2026-12-17T08:00:00Z',
                    'UEFA Champions League Women', 'Lyon (w)', 'Hacken (w)',
                    'RESULT_1X2', 'HOME_WIN', 'UNMATCHED', '{}'::jsonb
                )
                """,
                (pred_id, hashlib.sha256(pred_id.encode()).hexdigest(), source_code),
            )

        _migrate(url, "up-to", VERSION)

        # Dismiss pred_a on 2026-12-17.
        conn.execute(
            """
            INSERT INTO football.external_prediction_day_dismissals (
                prediction_id, dismissed_date, action, reason, acted_by
            ) VALUES (
                %s, '2026-12-17', 'DISMISS', 'Played yesterday', 'operator:test'
            )
            """,
            (pred_a,),
        )

        # pred_a is hidden from external_prediction_effective/current, while pred_b remains
        # visible and external_predictions raw row is preserved.
        assert (
            conn.execute(
                "SELECT 1 FROM football.external_prediction_current WHERE prediction_id = %s",
                (pred_a,),
            ).fetchone()
            is None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM football.external_prediction_current WHERE prediction_id = %s",
                (pred_b,),
            ).fetchone()
            is not None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM football.external_predictions WHERE prediction_id = %s",
                (pred_a,),
            ).fetchone()
            is not None
        )

        # Date-correcting pred_a to 2026-12-16 makes it visible on 2026-12-16 (day-scoped).
        conn.execute(
            """
            INSERT INTO football.external_prediction_date_corrections (
                prediction_id, corrected_prediction_date, reason, corrected_by
            ) VALUES (%s, '2026-12-16', 'Actual kickoff day', 'test')
            """,
            (pred_a,),
        )
        row = conn.execute(
            """
            SELECT prediction_date FROM football.external_prediction_effective
            WHERE prediction_id = %s
            """,
            (pred_a,),
        ).fetchone()
        assert row == (date(2026, 12, 16),)

        # Also test RESTORE on the same day.
        conn.execute(
            """
            INSERT INTO football.external_prediction_day_dismissals (
                prediction_id, dismissed_date, action, reason, acted_by
            ) VALUES (
                %s, '2026-12-16', 'DISMISS', 'Dismissed on 16th too', 'operator:test'
            )
            """,
            (pred_a,),
        )
        assert (
            conn.execute(
                "SELECT 1 FROM football.external_prediction_effective WHERE prediction_id = %s",
                (pred_a,),
            ).fetchone()
            is None
        )
        conn.execute(
            """
            INSERT INTO football.external_prediction_day_dismissals (
                prediction_id, dismissed_date, action, reason, acted_by
            ) VALUES (
                %s, '2026-12-16', 'RESTORE', 'Restored by user', 'operator:test'
            )
            """,
            (pred_a,),
        )
        assert (
            conn.execute(
                "SELECT 1 FROM football.external_prediction_effective WHERE prediction_id = %s",
                (pred_a,),
            ).fetchone()
            is not None
        )
