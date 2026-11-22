"""Bulk eligibility for external associations: confirm one exact proposal or explain why not."""

import pytest
from football.product.external_prediction_matching import POLICY_VERSION
from football.product.resolution_batches import validate_batch
from football.product.resolution_external_bulk import (
    ALREADY_RESOLVED,
    INDIVIDUAL,
    READY,
    gate,
    proposal,
)

FIXTURE, OTHER = "00000000-0000-4000-8000-00000000000a", "00000000-0000-4000-8000-00000000000b"


def candidate(fixture: str = FIXTURE, **changes) -> dict:
    return {
        "fixture_id": fixture,
        "effective_fixture_id": fixture,
        "home_team": "Home",
        "away_team": "Away",
        "competition": "Test League",
        "kickoff_at": "2026-11-20T15:00:00+00:00",
        "identity_status": "VERIFIED",
        "resolution_status": None,
        "orientation": "HOME_AWAY",
        "date_relation": "SAME_DAY",
        "competition_relation": "MATCH",
    } | changes


def facts(classification="CONTEXTUAL_MATCH", reason="UNIQUE_SAME_DAY", candidates=None, **changes):
    candidates = [candidate()] if candidates is None else candidates
    fixture = FIXTURE if classification == "CONTEXTUAL_MATCH" else None
    return {
        "classification": classification,
        "basis": "POLICY",
        "policy_version": POLICY_VERSION,
        "evidence": {"reason": reason, "fixture_id": fixture, "candidates": candidates},
        "verified": False,
        "refresh_pending": False,
        "disputed": set(),
    } | changes


def test_policy_contextual_match_proposes_its_own_fixture():
    found = proposal(facts())
    assert (found["category"], found["eligible"], found["outcome"]) == (
        "CONTEXTUAL_MATCH",
        True,
        READY,
    )
    assert found["fixture_id"] == FIXTURE
    assert found["candidate"]["competition"] == "Test League"


def test_verified_twin_contextual_match_keeps_the_policy_choice():
    twin = candidate(OTHER, identity_status="PROVISIONAL")
    found = proposal(facts(reason="UNIQUE_VERIFIED_TWIN", candidates=[candidate(), twin]))
    assert found["eligible"] and found["fixture_id"] == FIXTURE


def test_needs_review_with_one_confirmable_candidate_is_eligible():
    found = proposal(facts("NEEDS_REVIEW", "COMPETITION_UNCONFIRMED"))
    assert (found["category"], found["eligible"], found["fixture_id"]) == (
        "NEEDS_REVIEW",
        True,
        FIXTURE,
    )


@pytest.mark.parametrize(
    ("changes", "blocker", "outcome"),
    [
        ({"verified": True}, "ALREADY_ASSOCIATED", ALREADY_RESOLVED),
        ({"basis": "REVIEW"}, "ALREADY_ASSOCIATED", ALREADY_RESOLVED),
        ({"classification": "UNMATCHED"}, "NOT_A_BULK_CATEGORY", INDIVIDUAL),
        ({"evidence": None}, "NOT_EVALUATED", INDIVIDUAL),
        ({"policy_version": "OLD"}, "STALE_SUGGESTION", INDIVIDUAL),
        ({"refresh_pending": True}, "STALE_SUGGESTION", INDIVIDUAL),
        ({"disputed": {FIXTURE}}, "SCORE_DISAGREEMENT", INDIVIDUAL),
    ],
)
def test_contextual_match_safeguards(changes, blocker, outcome):
    found = proposal(facts(**changes))
    assert (found["eligible"], found["blocker"], found["outcome"]) == (False, blocker, outcome)
    assert found["explanation"]


@pytest.mark.parametrize(
    ("reason", "candidates", "blocker"),
    [
        ("MULTIPLE_CANDIDATES", [candidate(), candidate(OTHER)], "MULTIPLE_CANDIDATES"),
        ("COMPETITION_UNCONFIRMED", [candidate(), candidate(OTHER)], "AMBIGUOUS_CANDIDATES"),
        ("SOURCE_EVIDENCE_CONFLICT", None, "SOURCE_EVIDENCE_CONFLICT"),
        ("CANONICAL_IDENTITY_UNRESOLVED", None, "CANONICAL_IDENTITY_UNRESOLVED"),
        ("TEAM_CATEGORY_UNCONFIRMED", None, "TEAM_CATEGORY_UNCONFIRMED"),
        ("KICKOFF_MISMATCH", None, "KICKOFF_MISMATCH"),
        ("OPPONENT_UNCONFIRMED", None, "OPPONENT_UNCONFIRMED"),
        ("COMPETITION_UNCONFIRMED", [], "NO_PROPOSED_FIXTURE"),
        (
            "WEAK_CORROBORATION",
            [candidate(identity_status="QUARANTINED")],
            "IDENTITY_CONFLICT",
        ),
        (
            "WEAK_CORROBORATION",
            [candidate(resolution_status="AMBIGUOUS_QUARANTINED")],
            "IDENTITY_CONFLICT",
        ),
        ("DATE_OFFSET", [candidate(orientation="REVERSED")], "HOME_AWAY_REVERSED"),
    ],
)
def test_needs_review_requires_individual_decisions(reason, candidates, blocker):
    found = proposal(facts("NEEDS_REVIEW", reason, candidates))
    assert (found["eligible"], found["blocker"], found["outcome"]) == (False, blocker, INDIVIDUAL)
    assert found["explanation"]


def prepared(detail_facts: dict) -> dict:
    return {
        "detail": {
            "status": detail_facts["classification"],
            "decision": detail_facts["evidence"],
            "verified_association": detail_facts["verified"],
            "source": {"refresh_pending": detail_facts["refresh_pending"]},
            "decision_history": [
                {"basis": detail_facts["basis"], "policy_version": detail_facts["policy_version"]}
            ],
            "disputed_fixture_ids": sorted(detail_facts["disputed"]),
        }
    }


def request(fixture: str = FIXTURE, action: str = "APPROVE") -> dict:
    return {
        "case_key": "external_prediction:00000000-0000-4000-8000-000000000001",
        "action": action,
        "candidate": {"fixture_id": fixture},
    }


def test_gate_binds_the_exact_proposed_fixture_and_reports_resolved_records():
    assert gate(request(), prepared(facts())) is None
    assert gate(request(OTHER), prepared(facts()))[0] == INDIVIDUAL
    assert gate(request(), prepared(facts(basis="REVIEW")))[0] == ALREADY_RESOLVED
    assert gate(request(), prepared(facts("NEEDS_REVIEW", "MULTIPLE_CANDIDATES")))[0] == INDIVIDUAL
    # Individual review actions and other kinds are not bulk-gated.
    assert gate(request(action="REJECT"), prepared(facts(basis="REVIEW"))) is None
    assert gate({**request(), "case_key": "team:x"}, prepared(facts(basis="REVIEW"))) is None


def test_external_approvals_may_fill_one_page_but_other_batches_stay_at_twenty():
    external = [
        {**request(), "case_key": f"external_prediction:00000000-0000-4000-8000-{n:012d}"}
        for n in range(100)
    ]
    validate_batch(external)
    with pytest.raises(ValueError):
        validate_batch([*external, {**request(), "case_key": "external_prediction:extra"}])
    with pytest.raises(ValueError):
        validate_batch([*external[:20], {"case_key": "team:x", "action": "BLOCK"}])
    with pytest.raises(ValueError):
        validate_batch([{**item, "action": "REJECT"} for item in external[:21]])
