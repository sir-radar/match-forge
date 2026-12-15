from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

from football.product.score_refresh import (
    FIXTURE_DISPOSITIONS,
    build_fixture_outcomes,
    refresh_result,
)

NOW = datetime(2026, 12, 15, 16, 0, tzinfo=UTC)
WINDOW = (NOW - timedelta(days=1), NOW)


def test_fixture_dispositions_cover_all_required_states() -> None:
    expected = {
        "SCORE_UPDATED",
        "ALREADY_CORRECT",
        "CONSENSUS_APPLIED",
        "WAITING_FOR_VERIFICATION",
        "VERIFICATION_ALREADY_ACTIVE",
        "VERIFICATION_COMPLETED",
        "VERIFICATION_FAILED",
        "WAITING_FOR_REPAIR",
        "REPAIR_ALREADY_ACTIVE",
        "REPAIR_DISPATCH_FAILED",
        "IDENTITY_UNRESOLVED",
        "AMBIGUOUS_MATCH",
        "NO_PROVIDER_RECORD",
        "PROVIDER_HAS_NO_SCORE",
        "PROVIDER_UNAVAILABLE",
        "PROVIDER_DISABLED",
        "PROVIDER_RATE_LIMITED",
        "NOT_YET_PLAYED",
        "NOT_APPLICABLE",
    }
    assert expected <= FIXTURE_DISPOSITIONS


def test_build_fixture_outcomes_classifies_every_fixture() -> None:
    ids = [str(UUID(int=i)) for i in range(1, 12)]
    rows = [
        (ids[0], "POSTPONED", False, False, "VERIFIED", [], {}),
        (ids[1], "SCHEDULED", True, False, "VERIFIED", [], {}),
        (ids[2], "FINISHED", False, False, "VERIFIED", [], {}),
        (ids[3], "FINISHED", False, False, "VERIFIED", [], {}),
        (ids[4], "FINISHED", False, False, "VERIFIED", [], {}),
        (ids[5], "SCHEDULED", False, True, "PROVISIONAL", [], {}),
        (
            ids[6],
            "SCHEDULED",
            False,
            True,
            "VERIFIED",
            ["RESULT_CONFLICT"],
            {"p": "RESULT_CONFLICT"},
        ),
        (ids[7], "SCHEDULED", False, True, "VERIFIED", ["IDENTITY_UNRESOLVED"], {}),
        (ids[8], "SCHEDULED", False, True, "VERIFIED", ["PROVIDER_RATE_LIMITED"], {}),
        (ids[9], "SCHEDULED", False, True, "VERIFIED", ["NOT_YET_PUBLISHED"], {}),
        (ids[10], "SCHEDULED", False, True, "VERIFIED", [], {}),
    ]
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = rows
    outcomes = build_fixture_outcomes(
        conn,
        WINDOW,
        {"pitchapi": {"status": "COMPLETED"}},
        {ids[3], ids[4]},
        consensus={"applied": [ids[4]], "verification_needed": [ids[4]]},
        repair_plan={"actions": [{"worker": "COVERAGE_GAP_REPAIR", "fixture_ids": [ids[5]]}]},
    )
    assert outcomes[ids[0]]["disposition"] == "NOT_APPLICABLE"
    assert outcomes[ids[1]]["disposition"] == "NOT_YET_PLAYED"
    assert outcomes[ids[2]]["disposition"] == "ALREADY_CORRECT"
    assert outcomes[ids[3]]["disposition"] == "SCORE_UPDATED"
    assert outcomes[ids[4]]["disposition"] == "CONSENSUS_APPLIED"
    assert outcomes[ids[4]]["consensus_applied"] is True
    assert outcomes[ids[5]]["disposition"] == "WAITING_FOR_REPAIR"
    assert outcomes[ids[6]]["disposition"] == "WAITING_FOR_VERIFICATION"
    assert outcomes[ids[7]]["disposition"] == "AMBIGUOUS_MATCH"
    assert outcomes[ids[8]]["disposition"] == "PROVIDER_RATE_LIMITED"
    assert outcomes[ids[9]]["disposition"] == "PROVIDER_HAS_NO_SCORE"
    assert outcomes[ids[10]]["disposition"] == "NO_PROVIDER_RECORD"


def test_refresh_result_separates_execution_and_coverage_status() -> None:
    providers = {"pitchapi": {"status": "COMPLETED"}, "soccerway": {"status": "COMPLETED"}}
    # Providers succeeded cleanly, but 1 consensus score awaits verification -> INCOMPLETE coverage.
    res = refresh_result(
        {"VERIFIED": 10},
        1,
        providers,
        {},
        fixture_outcomes={"f1": {"disposition": "CONSENSUS_APPLIED", "consensus_applied": True}},
    )
    assert res["execution_status"] == "SUCCEEDED"
    assert res["coverage_status"] == "INCOMPLETE"
    assert res["consensus_applied"] == 1
    assert res["waiting_for_verification"] == 1

    # All verified and no pending verification/repair -> COMPLETE coverage.
    clean = refresh_result(
        {"VERIFIED": 10},
        2,
        providers,
        {},
        fixture_outcomes={"f1": {"disposition": "SCORE_UPDATED", "consensus_applied": False}},
    )
    assert clean["execution_status"] == "SUCCEEDED"
    assert clean["coverage_status"] == "COMPLETE"

    # Total provider failure -> FAILED execution, BLOCKED coverage.
    failed = refresh_result(
        {"UNRESOLVED": 3},
        0,
        providers,
        {"pitchapi": "err", "soccerway": "err"},
    )
    assert failed["execution_status"] == "FAILED"
    assert failed["coverage_status"] == "BLOCKED"
