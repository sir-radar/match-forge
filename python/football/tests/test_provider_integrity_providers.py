"""Unit tests for Stage 23 provider-independent assessment dispatcher."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from football.product.provider_integrity import checks, engine, policies, providers

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_is_test_artifact_provider() -> None:
    assert providers.is_test_artifact_provider("provider_00bff669480149e7b91dc1d20a4cc12c")
    assert providers.is_test_artifact_provider("provider_sprint2_058a02e982c541a89c951c281bf25592")
    assert not providers.is_test_artifact_provider("api_football")
    assert not providers.is_test_artifact_provider("football_data_uk")
    assert not providers.is_test_artifact_provider("provider_custom")


def test_list_registered_providers_returns_sorted_codes() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        ("api_football",),
        ("football_data_uk",),
        ("openfootball",),
        ("provider_00bff669480149e7b91dc1d20a4cc12c",),
        ("provider_sprint2_058a02e982c541a89c951c281bf25592",),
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
    assert len(providers.list_registered_providers(conn, include_test_artifacts=True)) == 7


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
        MagicMock(fetchall=MagicMock(return_value=[])),
    ]

    records, sources = providers._load_generic_records_with_sources(conn, "openfootball")
    assert sources == ["product_provider_fixture_observations"]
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


def test_generic_record_loading_falls_back_to_match_observations_and_mappings() -> None:
    fixture_mo = uuid4()
    fixture_map = uuid4()
    kickoff = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)

    conn = MagicMock()
    conn.execute.side_effect = [
        MagicMock(fetchall=MagicMock(return_value=[])),
        MagicMock(
            fetchall=MagicMock(
                return_value=[("mo-1", fixture_mo, kickoff, 3, 0, "completed")]
            )
        ),
        MagicMock(
            fetchall=MagicMock(
                return_value=[
                    ("mo-1", fixture_mo, kickoff, 3, 0, "FINISHED"),
                    ("map-2", fixture_map, kickoff, 1, 1, "FINISHED"),
                ]
            )
        ),
    ]

    records, sources = providers._load_generic_records_with_sources(conn, "statsbomb_open_data")
    assert sources == ["match_observations", "match_provider_mappings_product_fixtures"]
    assert [r.native_id for r in records] == ["mo-1", "map-2"]
    assert records[0].raw_status == "FINISHED"
    assert records[0].source_path == "match_observations/statsbomb_open_data"
    assert records[1].source_path == "match_provider_mappings/statsbomb_open_data"


def test_empty_records_complete_reports_insufficient_evidence_never_healthy() -> None:
    policy = policies.load_policy(REPO_ROOT / policies.POLICY_V1)
    conn = MagicMock()
    watermark = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    result = engine.complete(
        conn,
        uuid4(),
        policy=policy,
        records=[],
        findings={},
        assessed=set(),
        watermark=watermark,
        operational=engine.Operational(),
        summary={"adapter": "generic_observations", "record_count": 0, "data_sources": [], "input_status": "NO_ASSESSABLE_RECORDS"},
    )
    assert result["population_count"] == 0
    assert result["coverage"][engine.PROVIDER_SCOPE]["acquired"] == 0
    assert result["health"][engine.PROVIDER_SCOPE]["health"] == "INSUFFICIENT_EVIDENCE"
    assert result["health"][engine.PROVIDER_SCOPE]["rule"] == "NO_ASSESSABLE_RECORDS"
    assert result["summary"]["input_status"] == "NO_ASSESSABLE_RECORDS"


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
