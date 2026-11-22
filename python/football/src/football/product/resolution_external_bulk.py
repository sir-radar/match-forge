"""Which external associations an owner may confirm in bulk, and why others may not.

Bulk approval only confirms one existing, specific proposed fixture. It never chooses
among candidates and never settles a question the policy routed to review for an
identity, schedule or result reason. Anything else stays a single-case decision.
The same rules gate the listing (so the page can explain them) and every batch
preview and apply (so a request cannot bypass them).
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection

from football.product.external_prediction_matching import POLICY_VERSION, UNRESOLVED_RESOLUTIONS

# Contextual Matches (policy suggestions not yet confirmed) and Needs Review.
CATEGORIES = ("CONTEXTUAL_MATCH", "NEEDS_REVIEW")
# Needs Review reasons whose only open question is "is this the fixture?". Every other
# reason (identity, category, season, kickoff, orientation, ambiguity, conflicting
# source evidence) needs a decision beyond confirming a candidate. Fail closed: a new
# policy reason is individual until it is added here deliberately.
CONFIRMABLE_REVIEW_REASONS = frozenset(
    {"COMPETITION_UNCONFIRMED", "WEAK_CORROBORATION", "DATE_OFFSET"}
)

# Bulk outcomes reported per record.
READY = "READY"
ALREADY_RESOLVED = "ALREADY_RESOLVED"
INDIVIDUAL = "NEEDS_INDIVIDUAL_REVIEW"
FAILED = "FAILED"

EXPLANATIONS = {
    "NOT_EVALUATED": "Matching has not run for this pick; re-run fixture matching first.",
    "NOT_A_BULK_CATEGORY": "Only Contextual Matches and Needs Review can be approved in bulk.",
    "ALREADY_ASSOCIATED": "This pick already has a verified or reviewed association.",
    "STALE_SUGGESTION": "The suggestion predates the current matching policy, or a settlement "
    "refresh is still queued for it; retry after the refresh finishes or re-run fixture matching.",
    "NO_PROPOSED_FIXTURE": "There is no valid proposed fixture to confirm.",
    "AMBIGUOUS_CANDIDATES": "More than one candidate fixture is retained; choose one individually.",
    "IDENTITY_CONFLICT": "The proposed fixture's identity is quarantined or unresolved.",
    "SCORE_DISAGREEMENT": "Providers disagree about the proposed fixture's result.",
    "HOME_AWAY_REVERSED": "The source lists the teams the other way round; confirm the "
    "orientation individually.",
    "PROPOSAL_CHANGED": "The proposed fixture changed since it was selected; review it again.",
}


def disputed_fixtures(connection: Connection[Any], fixture_ids: list[str]) -> set[str]:
    """Candidate fixtures whose result is disputed or under an open owner review."""
    if not fixture_ids:
        return set()
    disputes = connection.execute(
        "SELECT to_regclass('football.product_result_disputes'),"
        "to_regclass('football.product_result_review_status')"
    ).fetchone()
    parts = []
    if disputes and disputes[0]:
        parts.append(
            "SELECT fixture_id FROM football.product_result_disputes "
            "WHERE fixture_id=ANY(%(ids)s::uuid[])"
        )
    if disputes and disputes[1]:
        parts.append(
            "SELECT fixture_id FROM football.product_result_review_status "
            "WHERE open AND fixture_id=ANY(%(ids)s::uuid[])"
        )
    if not parts:
        return set()
    rows = connection.execute(" UNION ".join(parts), {"ids": fixture_ids}).fetchall()
    return {str(row[0]) for row in rows}


def candidate_ids(evidence: dict[str, Any] | None) -> list[str]:
    if not evidence:
        return []
    return sorted(
        {str(item["effective_fixture_id"]) for item in evidence.get("candidates") or []}
        | {str(item["fixture_id"]) for item in evidence.get("candidates") or []}
    )


def proposal(facts: dict[str, Any]) -> dict[str, Any]:
    """The one association a bulk approval may confirm, or why it needs a single review.

    ``facts``: classification, basis, policy_version, evidence, verified,
    refresh_pending and disputed (fixture IDs with a disputed result).
    """
    classification, evidence = facts.get("classification"), facts.get("evidence") or {}
    reviewed = classification == "CONTEXTUAL_MATCH" and facts.get("basis") == "REVIEW"
    category = classification if classification in CATEGORIES and not reviewed else None
    candidates = [c for c in evidence.get("candidates") or [] if c.get("effective_fixture_id")]
    distinct = {str(c["effective_fixture_id"]) for c in candidates}
    if category == "CONTEXTUAL_MATCH":
        fixture = evidence.get("fixture_id")
    else:
        # Never a pick among several: only the single retained candidate is proposed.
        fixture = next(iter(distinct)) if len(distinct) == 1 else None
    chosen = [c for c in candidates if str(c["effective_fixture_id"]) == str(fixture)]
    disputed = facts.get("disputed") or set()
    # Ordered: the first failing check is the reason reported.
    checks = (
        ("ALREADY_ASSOCIATED", bool(facts.get("verified")) or reviewed),
        ("NOT_A_BULK_CATEGORY", category is None),
        ("NOT_EVALUATED", not evidence),
        (
            "STALE_SUGGESTION",
            facts.get("policy_version") != POLICY_VERSION or bool(facts.get("refresh_pending")),
        ),
        (
            str(evidence.get("reason")),
            category == "NEEDS_REVIEW" and evidence.get("reason") not in CONFIRMABLE_REVIEW_REASONS,
        ),
        ("AMBIGUOUS_CANDIDATES", category == "NEEDS_REVIEW" and len(distinct) > 1),
        ("NO_PROPOSED_FIXTURE", not fixture or not chosen),
        (
            "IDENTITY_CONFLICT",
            any(
                c.get("identity_status") == "QUARANTINED"
                or c.get("resolution_status") in UNRESOLVED_RESOLUTIONS
                for c in chosen
            ),
        ),
        ("HOME_AWAY_REVERSED", any(c.get("orientation") == "REVERSED" for c in chosen)),
        (
            "SCORE_DISAGREEMENT",
            str(fixture) in disputed or any(str(c["fixture_id"]) in disputed for c in chosen),
        ),
    )
    blocker = next((code for code, failed in checks if failed), None)
    return {
        "category": category,
        "eligible": blocker is None,
        "outcome": READY
        if blocker is None
        else ALREADY_RESOLVED
        if blocker == "ALREADY_ASSOCIATED"
        else INDIVIDUAL,
        "blocker": blocker,
        "explanation": None
        if blocker is None
        else EXPLANATIONS.get(
            blocker, "The review reason needs a decision beyond confirming a candidate."
        ),
        "fixture_id": str(fixture) if fixture and chosen else None,
        "review_reason": evidence.get("reason"),
        "candidate": _summary(chosen[0]) if chosen else None,
        "candidate_count": len(distinct),
    }


def _summary(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        key: candidate.get(key)
        for key in (
            "home_team",
            "away_team",
            "competition",
            "kickoff_at",
            "identity_status",
            "date_relation",
            "competition_relation",
            "orientation",
        )
    }


def detail_facts(detail: dict[str, Any]) -> dict[str, Any]:
    """Facts from an external case detail, as previews and approvals bind them."""
    history = detail.get("decision_history") or []
    latest = history[-1] if history else {}
    return {
        "classification": detail.get("status"),
        "basis": latest.get("basis"),
        "policy_version": latest.get("policy_version"),
        "evidence": detail.get("decision"),
        "verified": detail.get("verified_association"),
        "refresh_pending": (detail.get("source") or {}).get("refresh_pending"),
        "disputed": set(detail.get("disputed_fixture_ids") or []),
    }


def gate(request: dict[str, Any], prepared: dict[str, Any]) -> tuple[str, str] | None:
    """Block a bulk external approval that is not a confirmation of its exact proposal."""
    if not request["case_key"].startswith("external_prediction:") or request["action"] != "APPROVE":
        return None
    found = proposal(detail_facts(prepared["detail"]))
    if found["outcome"] == ALREADY_RESOLVED:
        return ALREADY_RESOLVED, found["explanation"]
    if not found["eligible"]:
        return INDIVIDUAL, found["explanation"]
    if (request.get("candidate") or {}).get("fixture_id") != found["fixture_id"]:
        return INDIVIDUAL, EXPLANATIONS["PROPOSAL_CHANGED"]
    return None


PAGE_FACTS = """
SELECT c.prediction_id::text,c.classification,c.basis,c.policy_version,c.evidence,
       eff.effective_match_status='MATCHED' AS verified,
       coalesce(work.generation>work.completed_generation,false) AS refresh_pending
FROM unnest(%s::uuid[]) k(prediction_id)
JOIN football.external_prediction_context_current c USING (prediction_id)
JOIN football.external_prediction_effective eff USING (prediction_id)
LEFT JOIN football.external_prediction_refresh_work work USING (prediction_id)
"""


def attach_proposals(connection: Connection[Any], items: list[dict[str, Any]]) -> None:
    """Add each listed external case's bulk proposal, read in two statements per page."""
    keys = {item["case_key"].split(":", 1)[1]: item for item in items}
    if not keys:
        return
    rows = connection.execute(PAGE_FACTS, (list(keys),)).fetchall()
    disputed = disputed_fixtures(
        connection, sorted({fixture for row in rows for fixture in candidate_ids(row[4])})
    )
    for prediction, classification, basis, version, evidence, verified, pending in rows:
        keys[prediction]["bulk"] = proposal(
            {
                "classification": classification,
                "basis": basis,
                "policy_version": version,
                "evidence": evidence,
                "verified": verified,
                "refresh_pending": pending,
                "disputed": disputed,
            }
        )
