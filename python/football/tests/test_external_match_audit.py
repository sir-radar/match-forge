"""External prediction match audit: outcome eligibility and the blind calibration summary."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import football.product.external_match_audit as audit

KICKOFF = datetime(2030, 3, 1, 15, tzinfo=UTC)
FIXTURE = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"


def _record(**change: Any) -> dict[str, Any]:
    record = {
        "prediction_id": "p1",
        "source_code": "r2bet",
        "prediction_date": "2030-03-01",
        "competition": "League",
        "current": "UNMATCHED",
        "current_classification": None,
        "current_reason": None,
        "policy_classification": "CONTEXTUAL_MATCH",
        "policy_reason": "UNIQUE_SAME_DAY",
        "policy_fixture_id": FIXTURE,
        "verified_fixture_id": None,
        "settlement_state": "PENDING",
        "collected_at": datetime(2030, 3, 1, 10, tzinfo=UTC),
        "date_status": "VERIFIED",
        "native_reference": None,
        "candidate_dates": ["SAME_DAY"],
    }
    return record | change


def _outcome(**change: Any) -> dict[str, dict[str, Any]]:
    row = {"final": True, "identity_status": "VERIFIED", "kickoff_at": KICKOFF}
    return {FIXTURE: row | change}


def test_a_contextual_match_on_a_verified_final_becomes_settleable_and_prospective() -> None:
    record = _record()
    audit._attach_outcome(record, _outcome())
    assert record["classification"] == "CONTEXTUAL_MATCH"
    assert record["newly_settleable"] is True
    assert record["prospective"] is True
    assert record["identity_status"] == "VERIFIED"
    assert record["collected_at"] == "2030-03-01T10:00:00+00:00"


def test_unverified_unfinished_late_or_settled_matches_gain_nothing() -> None:
    provisional = _record()
    audit._attach_outcome(provisional, _outcome(identity_status="PROVISIONAL"))
    assert provisional["newly_settleable"] is False
    unfinished = _record()
    audit._attach_outcome(unfinished, _outcome(final=False))
    assert unfinished["newly_settleable"] is False
    late = _record(collected_at=datetime(2030, 3, 1, 16, tzinfo=UTC))
    audit._attach_outcome(late, _outcome())
    assert late["prospective"] is False
    settled = _record(settlement_state="SETTLED")
    audit._attach_outcome(settled, _outcome())
    assert settled["newly_settleable"] is False
    unknown_date = _record(date_status="UNVERIFIED")
    audit._attach_outcome(unknown_date, _outcome())
    assert unknown_date["prospective"] is False


def test_a_verified_binding_keeps_its_classification_without_an_outcome() -> None:
    record = _record(current="VERIFIED", policy_fixture_id=None)
    audit._attach_outcome(record, {})
    assert record["classification"] == "VERIFIED"
    assert (record["newly_settleable"], record["prospective"], record["identity_status"]) == (
        False,
        False,
        None,
    )


def _attached(**change: Any) -> dict[str, Any]:
    record = _record(**change)
    audit._attach_outcome(record, _outcome())
    return record


def test_summary_counts_cohorts_and_blind_false_associations() -> None:
    records = [
        _attached(),
        _attached(
            prediction_id="p2",
            source_code="other",
            candidate_dates=["SAME_DAY", "ADJACENT_DAY"],
            native_reference="n2",
        ),
        _attached(
            prediction_id="p3",
            current="VERIFIED",
            current_reason="VERIFIED_PROVIDER_ID",
            verified_fixture_id=FIXTURE,
        ),
        _attached(
            prediction_id="p4",
            current="VERIFIED",
            verified_fixture_id=OTHER,
        ),
        _attached(
            prediction_id="p5",
            current="VERIFIED",
            verified_fixture_id=OTHER,
            policy_classification="NO_MATCH",
            policy_reason="NO_CANDIDATE",
            policy_fixture_id=None,
        ),
    ]
    summary = audit._summary(records)
    assert summary["total"] == 5
    assert summary["before"] == {"UNMATCHED": 2, "VERIFIED": 3}
    assert summary["after"] == {"CONTEXTUAL_MATCH": 2, "VERIFIED": 3}
    # Reasons describe only the predictions the policy would newly classify.
    assert summary["reasons"] == {"CONTEXTUAL_MATCH": {"UNIQUE_SAME_DAY": 2}}
    assert summary["by_source"]["other"] == {"CONTEXTUAL_MATCH": 1, "total": 1}
    assert summary["missing_native_reference"] == 4
    assert summary["newly_settleable"] == 2
    assert summary["candidate_cohorts"] == {
        "same_date_candidates": 2,
        "offset_candidates": 1,
        "offset_candidates_r2bet": 0,
        "both": 1,
    }
    calibration = summary["calibration"]
    assert calibration["verified_examples"] == 3
    assert calibration["policy_matched"] == 2
    assert calibration["false_associations"] == 1
    assert calibration["false_association_rate"] == 0.5
    assert calibration["abstained"] == {"NO_CANDIDATE": 1}
    assert calibration["disagreements"] == [
        {"prediction_id": "p4", "verified_fixture_id": OTHER, "policy_fixture_id": FIXTURE}
    ]
    stored = [row for row in summary["status_census"] if row["decision"] == "stored"]
    assert {row["reason"] for row in stored} == {"NOT_EVALUATED", "VERIFIED_PROVIDER_ID"}
    proposed = [row for row in summary["status_census"] if row["decision"] == "proposed"]
    assert sum(row["count"] for row in proposed) == 5
    assert {row["reason"] for row in proposed if row["classification"] == "VERIFIED"} == {
        "VERIFIED_PROVIDER_ID"
    }


def test_calibration_without_policy_matches_has_no_rate() -> None:
    assert audit._calibration([])["false_association_rate"] is None


def test_unresolved_patterns_aggregates_repeated_missing_aliases() -> None:
    r1 = _record(
        prediction_id="p1",
        source_code="predictz",
        policy_classification="NEEDS_REVIEW",
        policy_reason="OPPONENT_UNCONFIRMED",
        diagnosis={
            "category": "MISSING_TEAM_ALIAS",
            "unmatched_team_text": "Saburtalo Tbilisi",
            "candidate_team_id": "t1",
            "candidate_team_name": "FC Iberia 1999",
            "recommended_action": "CONFIRM_AND_REGISTER_TEAM_ALIAS",
        },
    )
    r2 = _record(
        prediction_id="p2",
        source_code="tips1960",
        policy_classification="NEEDS_REVIEW",
        policy_reason="OPPONENT_UNCONFIRMED",
        diagnosis={
            "category": "MISSING_TEAM_ALIAS",
            "unmatched_team_text": "Saburtalo Tbilisi",
            "candidate_team_id": "t1",
            "candidate_team_name": "FC Iberia 1999",
            "recommended_action": "CONFIRM_AND_REGISTER_TEAM_ALIAS",
        },
    )
    for r in (r1, r2):
        audit._attach_outcome(r, {})
    patterns = audit._summary([r1, r2])["unresolved_patterns"]
    assert len(patterns) == 1
    assert patterns[0]["prediction_count"] == 2
    assert patterns[0]["sources"] == ["predictz", "tips1960"]
    assert patterns[0]["unmatched_team_text"] == "Saburtalo Tbilisi"
