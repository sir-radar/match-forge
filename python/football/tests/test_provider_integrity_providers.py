"""Unit tests for Stage 23 provider-independent assessment dispatcher."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from football.product.provider_integrity import policies, providers

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_list_registered_providers_returns_sorted_codes() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        ("api_football",),
        ("football_data_uk",),
        ("openfootball",),
        ("soccervital",),
        ("soccerway",),
    ]
    assert providers.list_registered_providers(conn) == [
        "api_football",
        "football_data_uk",
        "openfootball",
        "soccervital",
        "soccerway",
    ]


def test_assess_all_providers_dispatches_and_isolates_failures() -> None:
    policy = policies.load_policy(REPO_ROOT / policies.POLICY_V1)
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        ("openfootball",),
        ("soccervital",),
        ("football_data_uk",),
    ]

    with (
        patch.object(providers.of_assessment, "assess", return_value={"id": "of"}) as mock_of,
        patch.object(providers.soccervital, "assess", return_value={"id": "sv"}) as mock_sv,
        patch.object(providers, "assess_registered_provider", side_effect=RuntimeError("boom")) as mock_gen,
    ):
        results = providers.assess_all_providers(conn, policy, actor="agent:test")

    assert mock_of.call_count == 1
    assert mock_sv.call_count == 1
    assert mock_gen.call_count == 1
    assert [r["status"] for r in results] == ["COMPLETED", "COMPLETED", "FAILED"]
    assert results[2]["error"] == "boom"
