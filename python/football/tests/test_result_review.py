"""Result review: which evidence is accepted and which owner decisions it can support.

A disputed served result is corrected only through governed recovery. Review records
the decision: evidence documents are validated strictly, only a final official claim
with retained evidence can be approved, and the submitter can never decide. The
database-backed registration is covered by the integration suite.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from football.product import result_review as review

DIGEST = "a" * 64


def claim(**changes: Any) -> dict[str, Any]:
    return {
        "claim_id": "federation",
        "source": "Federation results page",
        "authority": "OFFICIAL",
        "home": 2,
        "away": 1,
        "score_basis": "REGULATION_90",
        "finality": "FINAL",
        "citations": [{"url": "https://federation.example.org/match/1", "sha256": DIGEST}],
    } | changes


def evidence(**changes: Any) -> dict[str, Any]:
    return {
        "summary": "Served score differs from the federation record.",
        "conflict": "OFFICIAL_RECORD_CONFLICT",
        "claims": [claim()],
    } | changes


def test_valid_evidence_is_normalized() -> None:
    document = review.validate_evidence(
        evidence(
            summary="  padded  ",
            references=["Match report"],
            dependent_consumers={"forecast_settlement": 3},
        )
    )
    assert document["summary"] == "padded"
    assert document["claims"][0]["citations"] == [
        {
            "url": "https://federation.example.org/match/1",
            "title": None,
            "sha256": DIGEST,
            "retrieved_at": None,
        }
    ]
    assert document["missing_evidence"] == [] and document["references"] == ["Match report"]


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "evidence has only"),
        (evidence(extra=1), "evidence has only"),
        (evidence(conflict="OTHER"), "conflict must be one of"),
        (evidence(claims=[]), "one to twenty claims"),
        (evidence(claims=[claim(), claim()]), "claim_id values must be unique"),
        (evidence(claims=[claim(claim_id="served")]), "lowercase slug other than 'served'"),
        (evidence(claims=[claim(claim_id="Upper")]), "lowercase slug"),
        (evidence(claims=[claim(authority="RUMOUR")]), "authority must be one of"),
        (evidence(claims=[claim(score_basis="GUESS")]), "score_basis must be one of"),
        (evidence(claims=[claim(finality="SOON")]), "finality must be one of"),
        (evidence(claims=[claim(home=-1)]), "home must be a goal count"),
        (evidence(claims=[claim(away=True)]), "away must be a goal count"),
        (evidence(claims=[claim(citations=[])]), "one to twenty citations"),
        (evidence(claims=[claim(extra=1)]), "a claim has only"),
        (
            evidence(claims=[claim(citations=[{"url": "http://federation.example.org/"}])]),
            "must use https",
        ),
        (
            evidence(claims=[claim(citations=[{"url": "https://x.example/", "sha256": "ABC"}])]),
            "64 lowercase hex",
        ),
        (evidence(claims=[claim(citations=[{"url": "https://x.example/", "x": 1}])]), "citation"),
        (evidence(summary=" "), "summary must be a nonempty string"),
        (evidence(references="one"), "references must be a list"),
        (evidence(missing_evidence=[""]), "missing_evidence must be a nonempty string"),
        (evidence(dependent_consumers={"x": -1}), "maps a consumer name to a count"),
    ],
)
def test_malformed_evidence_is_refused(document: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        review.validate_evidence(document)


def test_seed_files_hold_version_one_cases_only(tmp_path: Path) -> None:
    fixture = "00000000-0000-0000-0000-000000000001"
    path = tmp_path / "cases.json"
    path.write_text(
        json.dumps({"version": 1, "cases": [{"fixture_id": fixture, "evidence": evidence()}]})
    )
    [(fixture_id, document)] = review.seed_cases(path)
    assert str(fixture_id) == fixture and document["conflict"] == "OFFICIAL_RECORD_CONFLICT"
    path.write_text(json.dumps({"version": 2, "cases": []}))
    with pytest.raises(ValueError, match="version: 1"):
        review.seed_cases(path)
    path.write_text(json.dumps({"version": 1, "cases": [{"fixture_id": fixture}]}))
    with pytest.raises(ValueError, match="fixture_id and evidence"):
        review.seed_cases(path)


def case(**claims: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "NEEDS_ADMIN_REVIEW",
        "claims": [claim() | {"claim_id": key} | value for key, value in claims.items()],
        "submitters": ["agent:reviewer-one"],
        "fixture": {"home_score": 1, "away_score": 1},
        "state": {"case_sha256": DIGEST, "revision_id": 4},
    }


def approve(claim_id: str) -> dict[str, Any]:
    return {"action": "APPROVE", "candidate": {"claim_id": claim_id}}


def test_only_a_final_official_claim_with_retained_evidence_is_approved() -> None:
    current = case(
        official={},
        secondary={"authority": "SECONDARY"},
        appeal={"finality": "UNDER_APPEAL"},
        partial={"away": None},
        unretained={"citations": [{"url": "https://x.example/", "sha256": None}]},
    )
    qualified = review.qualify(approve("official"), current)
    assert qualified["reason"] == "VERIFIED_OFFICIAL_CLAIM"
    for claim_id, message in (
        ("missing", "select one current claim"),
        ("secondary", "only an official claim"),
        ("appeal", "cannot be approved"),
        ("partial", "both scores"),
        ("unretained", "retained-evidence checksum"),
    ):
        with pytest.raises(ValueError, match=message):
            review.qualify(approve(claim_id), current)
    # Other actions record a decision without ever writing a result.
    assert review.qualify({"action": "DEFER"}, current)["reason"] == (
        "REVIEW_DECISION_ONLY_NO_RESULT_WRITE"
    )
    with pytest.raises(ValueError, match="not supported"):
        review.qualify({"action": "OVERRIDE"}, current)
    with pytest.raises(ValueError, match="closed"):
        review.qualify({"action": "DEFER"}, current | {"status": "APPROVED"})


def test_decisions_need_an_independent_reviewer_and_never_mutate_the_result() -> None:
    current = case(official={})
    prepared = {
        "detail": current,
        "qualification": review.qualify(approve("official"), current),
    }
    with pytest.raises(ValueError, match="independent reviewer"):
        review.decide(prepared, "agent:reviewer-one")
    decided = review.decide(prepared, "owner:radar")
    assert decided["approved"] == {
        "claim_id": "official",
        "home": 2,
        "away": 1,
        "score_basis": "REGULATION_90",
    }
    assert decided["domain_mutated"] is False
    assert decided["downstream_status"] == "CORRECTION_REQUIRES_GOVERNED_RECOVERY; NOT_APPLIED"
    deferred = review.decide(
        {"detail": current, "qualification": {"status": "QUALIFIED"}}, "owner:radar"
    )
    assert (deferred["approved"], deferred["downstream_status"]) == (None, "NO_RESULT_CHANGE")


def test_claims_list_the_served_result_then_providers_then_newest_registered_documents() -> None:
    detected = {
        "served": {"home": 1, "away": 1},
        "conflicts": [{"provider": "espn", "home": 2, "away": 1, "status": "FINISHED"}],
    }
    registered = [
        {"revision_id": 1, "evidence": {"claims": [claim(home=3)]}},
        {"revision_id": 2, "evidence": {"claims": [claim()]}},
    ]
    claims = review._claims(detected, registered)
    assert [item["claim_id"] for item in claims] == ["served", "provider:espn", "federation"]
    assert claims[0] == {"claim_id": "served", "source": "MatchForge", "authority": "SERVED",
                         "home": 1, "away": 1}  # fmt: skip
    assert (claims[2]["home"], claims[2]["revision_id"]) == (2, 2)  # the later document wins
    assert review._claims(None, []) == [
        {"claim_id": "served", "source": "MatchForge", "authority": "SERVED"}
    ]
