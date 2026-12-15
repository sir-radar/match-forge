from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

from football.product import result_recovery, score_refresh_repairs
from football.product.operational_provider_sync import OperationalProviderSync
from football.providers.pitchapi import PitchApiFixture

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
WINDOW = (NOW - timedelta(days=1), NOW)


def test_resolve_unique_candidate_under_score_only_skips_mapping_insert(
    tmp_path: Path,
) -> None:
    fixture_id = UUID("00000000-0000-0000-0000-000000000101")
    snapshot_id = UUID("00000000-0000-0000-0000-000000000102")
    conn = Mock()
    sync = OperationalProviderSync(conn, tmp_path, provider_code="pitchapi", score_only=True)
    sync._materialize_history_fixture = Mock(return_value=fixture_id)  # type: ignore[method-assign]
    sync._persist_deterministic_mapping = Mock()  # type: ignore[method-assign]
    sync._record_mapping_decision = Mock()  # type: ignore[method-assign]
    row = PitchApiFixture(
        provider_match_id="m_123",
        provider_competition_id="l_1",
        provider_competition_name="League",
        provider_home_team_id="t_h",
        provider_away_team_id="t_a",
        home_team_name="Home",
        away_team_name="Away",
        kickoff_at=NOW,
        status="FINISHED",
        provider_status="FT",
        home_score=2,
        away_score=0,
        minute=None,
        added_time=None,
        period=None,
        result_score_basis="REGULATION_90",
        source_updated_at=NOW,
        observed_at=NOW,
    )
    candidate = (fixture_id, UUID(int=2), UUID(int=3), UUID(int=4), None)

    resolved = sync._resolve_unique_candidate(row, snapshot_id, None, candidate)

    assert resolved == fixture_id
    sync._persist_deterministic_mapping.assert_not_called()
    assert sync.missing_mappings_detected == [
        {
            "provider": "pitchapi",
            "provider_match_id": "m_123",
            "fixture_id": str(fixture_id),
            "reason": "trusted_entities_unique_kickoff",
        }
    ]


def test_trusted_cross_provider_targets_skips_unscoped_or_feed_origin() -> None:
    conn = Mock()
    req_no_window = result_recovery.RecoveryRequest(limit=10)
    assert result_recovery.trusted_cross_provider_targets(conn, "pitchapi", req_no_window) == {}
    req_window = result_recovery.RecoveryRequest(limit=10, window=WINDOW)
    assert result_recovery.trusted_cross_provider_targets(conn, "soccervital", req_window) == {}
    conn.execute.assert_not_called()


def _mock_conn(rows: list[tuple[object, ...]], unlinked_count: int = 0) -> Mock:
    conn = Mock()
    conn.execute.side_effect = [
        Mock(fetchall=Mock(return_value=rows)),
        Mock(fetchone=Mock(return_value=(unlinked_count,))),
    ]
    return conn


def test_build_repair_plan_routes_and_deduplicates_workers() -> None:
    f1, f2, f3 = str(UUID(int=1)), str(UUID(int=2)), str(UUID(int=3))
    conn = _mock_conn(
        [
            (f1, "VERIFIED", True, True, False, False),
            (f2, "PROVISIONAL", False, False, True, False),
        ],
        unlinked_count=2,
    )
    providers = {
        "pitchapi": {
            "missing_mappings_detected": [{"fixture_id": f3, "provider_match_id": "m_3"}],
        }
    }
    plan = score_refresh_repairs.build_repair_plan(
        conn, WINDOW, providers, matchday=date(2026, 12, 14), timezone="UTC"
    )

    actions = {a["worker"]: a for a in plan["actions"]}
    assert set(actions) == {"RESOLVE_DUPLICATES", "COVERAGE_GAP_REPAIR"}
    assert set(actions["RESOLVE_DUPLICATES"]["issue_types"]) == {
        "DUPLICATE_FIXTURE",
        "KICKOFF_DRIFT",
    }
    assert set(actions["COVERAGE_GAP_REPAIR"]["issue_types"]) == {
        "PROVISIONAL_IDENTITY",
        "OBSERVATION_LINKAGE",
        "MISSING_PROVIDER_MAPPING",
    }
    assert plan["manual_review"] == [
        {
            "issue_type": "RESULT_CONFLICT",
            "route": "RESOLUTION_CENTER_REVIEW",
            "fixture_ids": [f2],
            "reason": "Conflicting final scores require manual Resolution Center review",
        }
    ]


def test_build_repair_plan_routes_kickoff_drift_and_missing_mapping_alone() -> None:
    f1, f2 = str(UUID(int=11)), str(UUID(int=12))
    conn = _mock_conn([(f1, "VERIFIED", False, True, False, False)], unlinked_count=0)
    providers = {
        "soccervital": {
            "missing_mappings_detected": [{"fixture_id": f2, "provider_match_id": "999"}],
        }
    }
    plan = score_refresh_repairs.build_repair_plan(
        conn, WINDOW, providers, matchday=date(2026, 12, 14), timezone="Africa/Lagos"
    )
    actions = {a["worker"]: a for a in plan["actions"]}
    assert set(actions) == {"CORRECT_FIXTURE_DATES", "RETRY_RECOVERABLE_MAPPINGS"}
    assert actions["CORRECT_FIXTURE_DATES"]["timezone"] == "Africa/Lagos"
    assert actions["RETRY_RECOVERABLE_MAPPINGS"]["fixture_ids"] == [f2]
