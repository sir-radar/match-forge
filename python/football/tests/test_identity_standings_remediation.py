"""Unit tests for Stage 4 identity, competition redirect, and standings remediation."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

from football.product.identity_standings_remediation import (
    _MERGE_CANDIDATES,
    run_identity_standings_remediation,
)


def test_merge_candidates_have_distinct_survivor_and_absorbed_uuids() -> None:
    assert len(_MERGE_CANDIDATES) >= 20
    for label, survivor, absorbed in _MERGE_CANDIDATES:
        assert label
        assert isinstance(survivor, UUID)
        assert isinstance(absorbed, UUID)
        assert survivor != absorbed


def test_run_identity_standings_remediation_skips_cleanly_without_soccerway_env(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._seed_aliases",
        lambda _conn: {"registered": 5, "skipped": 0},
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._redirect_trinidad_competition",
        lambda _conn: "REDIRECTED",
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._ensure_libya_shabab_al_ghar",
        lambda _conn: "CREATED_AND_MAPPED",
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._repair_bolivia_playoff_round",
        lambda _conn: 1,
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._repair_east_bengal_isl_conflation",
        lambda _conn: 4,
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._apply_governed_merges",
        lambda _conn: [{"label": "Salford City", "status": "MERGED", "pairs": 2}],
    )
    with patch(
        "football.product.identity_standings_remediation.SoccerwaySource",
        side_effect=RuntimeError("SOCCERWAY_BASE_URL not configured"),
    ):
        result = run_identity_standings_remediation(MagicMock())

    assert result["aliases"] == {"registered": 5, "skipped": 0}
    assert result["trinidad_redirect"] == "REDIRECTED"
    assert result["libya_shabab_al_ghar"] == "CREATED_AND_MAPPED"
    assert result["bolivia_playoff_repaired"] == 1
    assert result["east_bengal_isl_repaired"] == 4
    assert result["standings_sync"]["status"] == "SKIPPED_NO_CLIENT"
