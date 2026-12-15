"""Centralized market rectification migration: tables, view projection, and rollback."""

from __future__ import annotations

import uuid

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261215121031"
VERSION = "20261215213132"


def test_centralized_market_rectification_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as conn:
        pred_id = str(uuid.uuid4())
        conn.execute("SELECT football.authorize_worker_publication()")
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
                'Premier League', 'Arsenal', 'Chelsea',
                'UNMAPPED', 'DNB(1)', 'UNMATCHED', '{}'::jsonb
            )
            """,
            (pred_id, f"rev-{pred_id}"),
        )

        _migrate(url, "up-to", VERSION)

        conn.execute(
            """
            INSERT INTO football.market_alias_overrides (
                raw_label, normalized_key, provider_code,
                canonical_market_id, canonical_selection, reason
            ) VALUES (
                'DNB(1)', 'dnb(1)', 'r2bet',
                'DRAW_NO_BET', 'HOME', 'Centralized DNB(1) alias'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO football.external_prediction_market_resolutions (
                prediction_id, original_market, original_selection,
                canonical_market_id, canonical_selection, basis, reason
            ) VALUES (
                %s, 'UNMAPPED', 'DNB(1)',
                'DRAW_NO_BET', 'HOME', 'AUTO_TAXONOMY', 'Recovered via taxonomy'
            )
            """,
            (pred_id,),
        )

        effective = conn.execute(
            "SELECT market, selection FROM football.external_prediction_effective "
            "WHERE prediction_id = %s",
            (pred_id,),
        ).fetchone()
        assert effective == ("DRAW_NO_BET", "HOME")

        raw = conn.execute(
            "SELECT market, selection FROM football.external_predictions WHERE prediction_id = %s",
            (pred_id,),
        ).fetchone()
        assert raw == ("UNMAPPED", "DNB(1)")

        _migrate(url, "down-to", PREVIOUS)
        restored = conn.execute(
            "SELECT market, selection FROM football.external_prediction_effective "
            "WHERE prediction_id = %s",
            (pred_id,),
        ).fetchone()
        assert restored == ("UNMAPPED", "DNB(1)")
