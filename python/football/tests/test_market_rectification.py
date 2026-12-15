"""Tests for centralized market rectification, alias overrides, and provider coverage."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from football.markets.interpreter import interpret_market
from football.markets.rectification import (
    ImmutableMarketResolutionError,
    load_active_alias_overrides,
    provider_market_coverage_report,
    record_alias_override,
    record_prediction_market_resolution,
)

from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261215213132"


def test_alias_override_and_immutable_resolution_governance() -> None:
    with isolated_database(VERSION) as url, psycopg.connect(url, autocommit=True) as conn:
        pred_id = uuid.uuid4()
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
                'UNMAPPED', 'Special DNB Home', 'UNMATCHED', '{}'::jsonb
            )
            """,
            (pred_id, f"rev-{pred_id}"),
        )

        # 1. Record alias override and verify interpreter picks it up
        first_override = record_alias_override(
            conn,
            raw_label="Special DNB Home",
            canonical_market_id="DRAW_NO_BET",
            canonical_selection="HOME",
            provider_code="r2bet",
            reason="Verified R2Bet label",
        )
        assert first_override is not None
        overrides = load_active_alias_overrides(conn)
        interpreted = interpret_market(
            "Special DNB Home", provider_code="r2bet", alias_overrides=overrides
        )
        assert (interpreted.recognized, interpreted.market_id, interpreted.selection) == (
            True,
            "DRAW_NO_BET",
            "HOME",
        )

        # 2. Record approved immutable resolution and verify overwrite protection
        res_id = record_prediction_market_resolution(
            conn,
            prediction_id=pred_id,
            canonical_market_id="DRAW_NO_BET",
            canonical_selection="HOME",
            basis="ADMIN_RECTIFICATION",
            reason="Approved by admin",
            approved_immutable=True,
        )
        assert res_id is not None

        with pytest.raises(ImmutableMarketResolutionError):
            record_prediction_market_resolution(
                conn,
                prediction_id=pred_id,
                canonical_market_id="RESULT_1X2",
                canonical_selection="HOME_WIN",
                basis="AUTO_TAXONOMY",
                reason="Should not overwrite immutable",
            )

        # 3. Coverage report reflects recognized prediction
        coverage = {c.source_code: c for c in provider_market_coverage_report(conn)}
        assert coverage["r2bet"].recognized_predictions == 1
        assert coverage["r2bet"].unmapped_predictions == 0
        assert coverage["r2bet"].recognition_rate == 1.0
