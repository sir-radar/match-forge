"""Unit tests for Stage 23 provider-independent assessment dispatcher."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from football.product.provider_integrity import checks, policies, providers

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


def test_generic_record_loading_and_score_contradiction_wiring() -> None:
    policy = policies.load_policy(REPO_ROOT / policies.POLICY_V1)
    fixture_id = uuid4()
    kickoff = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)

    conn = MagicMock()
    conn.execute.side_effect = [
        MagicMock(
            fetchall=MagicMock(
                return_value=[("m-1", fixture_id, kickoff, 2, 1, "FINISHED")]
            )
        ),
        MagicMock(
            fetchall=MagicMock(
                return_value=[(fixture_id, "football_data_uk", "obs-9", kickoff, 1, 1)]
            )
        ),
    ]

    records = providers._load_generic_records(conn, "openfootball")
    assert len(records) == 1
    assert isinstance(records[0], checks.Record)
    assert records[0].home_goals == 2
    assert records[0].away_goals == 1
    assert records[0].kickoff_at == kickoff

    findings = providers._compare_independent_scores(
        conn, "openfootball", policy, records, kind=checks.FULL, watermark=kickoff
    )
    assert "m-1" in findings
    assert findings["m-1"][0].check == "SCORE_CONTRADICTION"
    assert findings["m-1"][0].status == "SUSPECTED"


def test_assess_all_providers_dispatches_data_root_and_isolates_failures() -> None:
    policy = policies.load_policy(REPO_ROOT / policies.POLICY_V1)
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        ("openfootball",),
        ("soccervital",),
        ("football_data_uk",),
    ]
    data_root = Path("/tmp/test-data-root")

    with (
        patch.object(providers.of_assessment, "assess", return_value={"id": "of"}) as mock_of,
        patch.object(providers.soccervital, "assess", return_value={"id": "sv"}) as mock_sv,
        patch.object(
            providers, "assess_registered_provider", side_effect=RuntimeError("boom")
        ) as mock_gen,
    ):
        results = providers.assess_all_providers(
            conn, policy, actor="agent:test", data_root=data_root
        )

    mock_of.assert_called_once_with(
        conn, kind=checks.FULL, policy=policy, data_root=data_root, actor="agent:test"
    )
    mock_sv.assert_called_once_with(conn, policy=policy, actor="agent:test")
    assert mock_gen.call_count == 1
    assert [r["status"] for r in results] == ["COMPLETED", "COMPLETED", "FAILED"]
    assert results[2]["error"] == "boom"


def test_openfootball_without_data_root_fails_cleanly_in_assess_all() -> None:
    policy = policies.load_policy(REPO_ROOT / policies.POLICY_V1)
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [("openfootball",), ("soccervital",)]
    with patch.object(providers.soccervital, "assess", return_value={"id": "sv"}):
        results = providers.assess_all_providers(conn, policy, actor="agent:test")
    assert results[0]["status"] == "FAILED"
    assert "data_root" in results[0]["error"]
    assert results[1]["status"] == "COMPLETED"
