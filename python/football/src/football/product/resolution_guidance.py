"""Plain-language problems and the action-discovery contract for each case.

The web client renders what this module returns; it never infers eligibility,
authorization or correctness from case-key prefixes. Eligibility here is a
precondition check only. Preview still runs the owning domain's qualification,
and apply still requires owner approval, a fresh evidence version and locks.
"""

from __future__ import annotations

from typing import Any

LABELS = {
    "APPROVE": "Verify mapping",
    "REJECT": "Reject candidate",
    "CORRECT": "Correct mapping",
    "QUARANTINE": "Quarantine mapping",
    "REQUEST_EVIDENCE": "Request more evidence",
    "BLOCK": "Mark as blocked",
    "REVALIDATE": "Recheck after changes",
    "RESOLVE_DUPLICATE": "Link to the retained fixture",
    "DEFER": "Defer review",
    "VERIFY": "Verify file integrity",
    "RECOVER": "Recover file bytes",
    "EXCLUDE": "Exclude this file from use",
    "RECHECK_PARITY": "Recheck parity evidence",
    "REHEARSE_STAGE": "Run isolated rehearsal",
    "ROLLBACK_STAGE": "Test rollback",
    "SWITCH_STAGE": "Switch production stage",
}

EFFECTS = {
    "APPROVE": "Admits this mapping for future decisions. Earlier forecasts stay unchanged.",
    "REJECT": "Records that the chosen candidate is not this entity.",
    "CORRECT": "Moves the contradicted fixture link to the chosen mapping and queues "
    "requalification of affected fixtures.",
    "QUARANTINE": "Withdraws current trust prospectively; affected fixtures are rechecked.",
    "REQUEST_EVIDENCE": "Records that more source evidence is needed. Nothing else changes.",
    "BLOCK": "Records that this case cannot be resolved with current evidence.",
    "REVALIDATE": "Queues a recheck of affected fixtures; nothing is admitted.",
    "RESOLVE_DUPLICATE": "Links the provider fixture to the retained candidate using the "
    "existing reviewed-fixture rules.",
    "DEFER": "Records a deferral. The case stays open.",
    "VERIFY": "Re-verifies the original bytes against their registered checksum.",
    "RECOVER": "Queues publication of retained bytes that exactly match the registration.",
    "EXCLUDE": "Records an exclusion for this case only. Full-data parity stays blocked.",
    "RECHECK_PARITY": "Rechecks retained comparison evidence and current diagnostics. This is "
    "never a full production-scope parity run.",
    "REHEARSE_STAGE": "Runs the stage on an isolated database and restores the prior route.",
    "ROLLBACK_STAGE": "Verifies that the isolated rehearsal restores the original route.",
    "SWITCH_STAGE": "Would move production traffic to the new stage.",
}

# Specific reasons first; anything else is humanized from the stable code.
PROBLEMS = {
    "NATIVE_IDENTITY_CONTRADICTED": "Verified fixture records disagree about this provider link.",
    "SETTLEMENT_ASSOCIATION_REVIEW": "The suggested fixture differs from the occurrence "
    "that supports the accepted settlement.",
    "SOURCE_EVIDENCE_CONFLICT": "The prediction source gives conflicting fixture references.",
    "CANONICAL_IDENTITY_UNRESOLVED": "The fixture identity must be verified before this pick "
    "can be linked.",
    "MULTIPLE_CANDIDATES": "More than one fixture fits the retained prediction evidence.",
    "CANONICAL_HISTORY_COLLISION": "A retained history row uses a team at this kickoff.",
    "MAPPED": "Soccerway found one verified fixture.",
    "AMBIGUOUS_NATIVE_IDS": "Multiple Soccerway IDs identify this fixture.",
    "NO_CANDIDATE_IN_LISTING_WINDOW": "The listing contained no fixture in the kickoff window.",
    "NO_VERIFIED_CANDIDATE": "The listing contained nearby fixtures, but identity was unproven.",
    "LISTING_UNAVAILABLE": "The Soccerway daily listing was unavailable.",
    "LISTING_PROCESSING_FAILED": "The Soccerway listing could not be recorded or reconciled.",
    "NO_CANDIDATE_COMPETITION": "No verified fixture shares a kickoff and a team with this "
    "provider competition yet.",
    "TOO_FEW_ALIGNED_FIXTURES": "Too few of this provider competition's fixtures align with "
    "verified fixtures to prove its identity.",
    "CONFLICTING_SCHEDULE_EVIDENCE": "Too many of this provider competition's fixtures "
    "contradict the candidate's verified schedule.",
    "AMBIGUOUS_COMPETITION": "The schedule aligns with more than one MatchForge competition.",
    "COMPETITION_ALREADY_MAPPED_ELSEWHERE": "The schedule aligns with a competition other than "
    "the one this provider competition is already mapped to.",
    "RETAINED_SOURCE_EVIDENCE_REQUIRED": "The provider's retained source does not prove this "
    "mapping yet.",
    "ADMISSION_OR_REVIEW_EVIDENCE_REQUIRED": "No admission or review has verified this mapping.",
    "PROVISIONAL_FIXTURE_IDENTITY": "The fixture's canonical identity is still provisional.",
    "ORIGIN_UUID_MISMATCH": "The provider's retained origin points to a different canonical "
    "entity than this mapping.",
    "AMBIGUOUS_QUARANTINED": "Several records may describe this fixture, so it is quarantined "
    "until one is chosen with evidence.",
    "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED": "A team would play twice at once, so the fixture "
    "is quarantined.",
    "REGISTERED_FILE_MISSING": "A registered source file is missing from retained storage.",
    "REGISTERED_SIZE_MISMATCH": "A retained source file has a different size from its "
    "registration.",
    "REGISTERED_LAYOUT_UNVERIFIABLE": "The registered file location cannot be resolved from "
    "its manifest.",
    "REGISTERED_PATH_NOT_A_REGULAR_FILE": "The registered path is not a regular file.",
    "REGISTERED_BYTES_UNAVAILABLE_OR_CHECKSUM_MISMATCH": "Retained bytes are missing or do not "
    "match the registered checksum.",
    "MISSING_SCORE": "The fixture finished but has no final score.",
    "OVERDUE_UNFINISHED": "Kick-off was over four hours ago but the fixture is not finished.",
    "AWAITING_RESCHEDULE": "The fixture is postponed and needs a verified replacement kickoff.",
    "SCORE_BASIS_UNKNOWN": "The final score exists but whether it is after 90 minutes is unknown.",
    "HISTORY_UNQUALIFIED": "The final score exists but has not qualified as team history.",
    "PROVIDER_FINAL_DISAGREEMENT": "Providers report different final scores for this fixture.",
    "RESULT_STATUS_CONFLICT": "Sources disagree whether this match finished, was awarded or "
    "was abandoned.",
    "OFFICIAL_RECORD_CONFLICT": "Official records contradict the served result.",
    "SCORE_BASIS_CONFLICT": "Sources give different score bases, such as the on-field score "
    "and an awarded result.",
    "APPEAL_PENDING": "An official decision on this result can still be appealed.",
    "IDENTITY_UNVERIFIED": "The official record is not yet linked to this fixture by a verified "
    "native ID.",
    "SUPERSEDING_OFFICIAL_REVISION": "A newer official revision may supersede the served result.",
    "PROVIDER_CONFLICTS_CLEARED": "Provider results now agree.",
}

# A disputed result never changes the served score from this page.
RESULT_REVIEW_ACTIONS = {
    "APPROVE": (
        "Approve verified official result",
        "Records the selected official claim as the verified result. The served score is not "
        "changed here; a different value is corrected through governed recovery.",
    ),
    "REJECT": (
        "Reject this evidence",
        "Records that the current evidence does not support a correction. The served result "
        "stays as it is, and new evidence reopens the case.",
    ),
    "REQUEST_EVIDENCE": (
        "Request more evidence",
        "Keeps the case open and the automatic correction paused until evidence is added.",
    ),
    "BLOCK": (
        "Keep the hold",
        "Keeps the case open and the automatic correction paused. Nothing else changes.",
    ),
    "DEFER": ("Defer review", "Records a deferral. The case stays open and paused."),
}

RESULT_OUTCOMES = {
    "RECOVERED": ("Recovered and verified", "done"),
    "CORRECTED": ("Corrected and verified", "done"),
    "VERIFIED_UNCHANGED": ("Checked; the recorded result is correct", "done"),
    "NOT_RETURNED": ("No records returned by the provider", "waiting"),
    "NOT_YET_PUBLISHED": ("Provider has not published the result yet", "waiting"),
    "SCORE_BASIS_UNAVAILABLE": (
        "Provider does not say whether the score is after 90 minutes",
        "blocked",
    ),
    "IDENTITY_UNRESOLVED": ("Identity not verified for this provider", "blocked"),
    "RESULT_CONFLICT": ("Providers report conflicting results", "blocked"),
    "QUALIFICATION_FAILED": ("Evidence available but did not qualify", "blocked"),
    "PROVIDER_UNAVAILABLE": ("Provider request failed; it will be retried", "waiting"),
    "PROVIDER_RATE_LIMITED": (
        "Provider rate limit reached; waiting for the next window",
        "waiting",
    ),
}


def humanize(code: Any) -> str:
    if not isinstance(code, str) or not code:
        return "No reason was recorded."
    if code in PROBLEMS:
        return PROBLEMS[code]
    text = code.split(";", 1)[0].replace("_", " ").strip().lower()
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


def _external_step(status: Any, reason: Any) -> str:
    if reason in {"NATIVE_IDENTITY_CONTRADICTED", "CANONICAL_IDENTITY_UNRESOLVED"}:
        return "Review fixture identity evidence"
    if reason == "SETTLEMENT_ASSOCIATION_REVIEW":
        return "Verify the original occurrence"
    return {
        "NEEDS_REVIEW": "Review prediction fixture",
        "UNMATCHED": "Re-run fixture matching",
        "CONTEXTUAL_MATCH": "Confirm suggested fixture",
    }.get(str(status), "Check association")


def item_summary(view: str, item: dict[str, Any]) -> dict[str, str]:
    """A one-line problem and the next step for a list row."""
    kind, status = item.get("kind") or view, item.get("status")
    reason = item.get("reason") or item.get("recovery_reason")
    if view == "parity":
        return {"problem": humanize(reason), "next_step": "Inspect parity check"}
    if view == "cutover":
        return {"problem": humanize(reason), "next_step": "Inspect migration blocker"}
    if view == "history":
        source = {
            "product_identity_admissions": "Identity admission",
            "product_provider_mapping_decisions": "Provider fixture decision",
            "resolution_review_events": "Owner decision",
            "product_result_review_revisions": "Result evidence",
            "resolution_case_dispositions": "Terminal disposition",
        }.get(str(item.get("source")), "Fixture resolution")
        provider = f" · {item['provider']}" if item.get("provider") else ""
        return {
            "problem": humanize(reason),
            "next_step": "Show decision details",
            "name": f"{source}{provider}",
        }
    if kind == "result_review":
        step = {
            "NEEDS_ADMIN_REVIEW": "Review disputed result",
            "EVIDENCE_REQUESTED": "Add the requested evidence",
            "DEFERRED": "Review deferred result",
            "HELD": "Review held result",
        }.get(str(status), "Show decision")
        return {"problem": humanize(reason), "next_step": step}
    if view == "results":
        problem = (
            "The fixture is recorded as postponed; a final result is not expected yet."
            if status == "AWAITING_RESCHEDULE"
            else humanize(reason)
        )
        return {"problem": problem, "next_step": result_step(item)}
    read_only_steps = {
        "resource": "Review unavailable file",
        "dataset": "Review unavailable file",
        "fixture_discovery": "Inspect the Soccerway discovery attempt",
    }
    if kind in read_only_steps:
        return {"problem": humanize(reason), "next_step": read_only_steps[kind]}
    if kind == "external_prediction":
        return {"problem": humanize(reason), "next_step": _external_step(status, reason)}
    if kind == "provider_competition":
        step = (
            "Review conflicting schedules"
            if status == "CONTRADICTORY"
            else "Wait for more fixtures"
        )
        return {"problem": humanize(reason), "next_step": step}
    if kind == "fixture":
        native = str(item.get("case_key", "")).startswith("fixture:")
        step = (
            "Inspect history qualification"
            if status == "BLOCKED"
            else "Review conflicting provider fixture"
            if native and status == "CONTRADICTORY"
            else "Review provider fixture match"
            if native and status == "REVIEW_REQUIRED"
            else "Check provider fixture match"
            if native
            else "Review fixture identity"
        )
        return {"problem": humanize(reason), "next_step": step}
    step = {
        "VERIFIED": "No action needed",
        "NEEDS_REVIEW": "Review proposed match",
        "CONTRADICTORY": "Review conflicting mapping",
        "BLOCKED": "Find missing provider evidence",
        "UNRESOLVED": "Verify team mapping" if kind == "team" else "Verify competition mapping",
    }.get(str(status), "Review case")
    return {"problem": humanize(reason), "next_step": step}


def result_step(item: dict[str, Any]) -> str:
    if item.get("status") == "AWAITING_RESCHEDULE":
        return "Inspect postponed fixture"
    if item.get("identity_status") != "VERIFIED":
        return "Verify fixture identity first"
    if item.get("in_progress"):
        return "Recovery in progress"
    if item.get("next_check_at") and not item.get("due"):
        return "Waiting for next provider check"
    if not item.get("routed"):
        return "No exact provider route for a manual check"
    return "Recover missing result"


def action(name: str, eligible: bool, blocked: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "action": name,
        "label": LABELS[name],
        "effect": EFFECTS[name],
        "eligible": eligible,
        "blocked_reason": None if eligible else blocked,
        # Every applied decision records an audit event under owner approval.
        "approval_required": True,
        **extra,
    }


def review_actions() -> list[dict[str, Any]]:
    return [action(name, True) for name in ("REQUEST_EVIDENCE", "BLOCK", "DEFER")]


def fixture_discovery_guidance(_kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    mapped = detail["status"] == "RESOLVED"
    history_collision = detail["reason"] == "CANONICAL_HISTORY_COLLISION"
    return {
        "problem": humanize(detail["reason"]),
        "owner": "Soccerway fixture discovery",
        "auto_recoverable": not mapped,
        "missing_evidence": (
            ["An identity decision linking or distinguishing the colliding fixtures."]
            if history_collision and not mapped
            else []
        ),
        "blockers": [],
        "expected_impact": (
            "The fixture has a verified binding."
            if mapped
            else "Historical backfill retries once the identity conflict is resolved."
            if history_collision
            else "A live session retries this fixture when it is due and in the live window."
        ),
        "downstream": "Only verified bindings can contribute scores.",
        "actions": [],
    }


def case_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    builder = {
        "provider_competition": alignment_guidance,
        "team": mapping_guidance,
        "competition": mapping_guidance,
        "fixture": native_fixture_guidance,
        "fixture_discovery": fixture_discovery_guidance,
        "fixture_record": fixture_record_guidance,
        "external_prediction": external_guidance,
        "result_review": result_review_guidance,
        "resource": file_guidance,
        "dataset": file_guidance,
        "parity": parity_guidance,
        "stage": stage_guidance,
    }[kind]
    result = builder(kind, detail)
    actions = result["actions"]
    wanted = result.pop("recommend", None)
    recommended = next((item for item in actions if item["action"] == wanted), None)
    if recommended is not None and not recommended["eligible"]:
        recommended = None
    return {
        **result,
        "recommended": recommended,
        "approval_required": any(item["approval_required"] for item in actions),
    }


def mapping_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    status, decision = detail.get("status"), detail.get("decision") or {}
    candidates = detail.get("candidates") or []
    explicit = [c for c in candidates if c.get("reason") == "EXISTING_EXPLICIT_CROSSWALK"]
    corrections = detail.get("correction_options") or []
    closed = detail.get("mapping_closed_at") is not None
    approvable = decision.get("disposition") in {"ORIGIN_ANCHOR", "CROSSWALK"} and not closed
    actions = [
        action(
            "APPROVE",
            approvable and status != "VERIFIED",
            "Already verified"
            if status == "VERIFIED"
            else "A closed mapping needs a linked reconstruction"
            if closed
            else "No retained admission evidence proposes this mapping",
        ),
        action(
            "REJECT",
            bool(candidates),
            "No retained candidate to reject",
            options=[
                {
                    "value": {"target_mapping_id": c["mapping_id"]},
                    "label": f"{c.get('name') or c.get('provider_id')} ({c.get('provider')})",
                    "basis": humanize(c.get("reason")),
                }
                for c in candidates
                if c.get("mapping_id")
            ],
        ),
        *(
            [
                action(
                    "CORRECT",
                    bool(corrections) and bool(candidates),
                    "No contradicted fixture link to correct",
                    options=[
                        {
                            "value": {
                                "target_mapping_id": c["mapping_id"],
                                "original_decision_id": o["original_decision_id"],
                                "fixture_registration_id": o["fixture_registration_id"],
                                "orientation": o["orientation"],
                            },
                            "label": f"Use {c.get('name')} ({c.get('provider')}) as the "
                            f"{o['orientation'].lower()} team",
                            "basis": humanize(c.get("reason")),
                        }
                        for o in corrections
                        # Explicit crosswalks first; the correction owner qualifies each choice.
                        for c in explicit + [c for c in candidates if c not in explicit]
                        if c.get("mapping_id")
                    ][:20],
                )
            ]
            if kind == "team"
            else []
        ),
        action("QUARANTINE", status == "VERIFIED", "Only a verified mapping can be quarantined"),
        action("REVALIDATE", True),
        *review_actions(),
    ]
    recommend = (
        None
        if status == "VERIFIED"
        else "APPROVE"
        if approvable
        else "CORRECT"
        if status == "CONTRADICTORY" and corrections
        else "REQUEST_EVIDENCE"
    )
    affected = len(detail.get("affected_fixtures") or [])
    more = "+" if detail.get("affected_fixtures_has_more") else ""
    return {
        "problem": humanize(decision.get("reason")),
        "owner": "Identity admissions and corrections",
        "missing_evidence": []
        if approvable or status == "VERIFIED"
        else ["Retained provider evidence linking this provider entity to the canonical one"],
        "auto_recoverable": False,
        "expected_impact": f"{affected}{more} fixtures use this {kind}.",
        "downstream": "Approved changes queue requalification of affected fixtures, then "
        "forecast, report and settlement refreshes. Each stays pending until its worker "
        "verifies it.",
        "blockers": [] if approvable else [humanize(decision.get("reason"))],
        "actions": actions,
        "recommend": recommend,
    }


def native_fixture_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    decision = detail.get("decision") or {}
    observation = detail.get("observation") or {}
    target, snapshot = decision.get("candidate_fixture_id"), observation.get("source_snapshot_id")
    resolvable = bool(target and snapshot)
    actions = [
        action(
            "RESOLVE_DUPLICATE",
            resolvable,
            "No retained candidate fixture and source observation to compare",
            options=[
                {
                    "value": {"fixture_id": str(target), "source_snapshot_id": str(snapshot)},
                    "label": "Link to the retained candidate fixture",
                    "basis": "Candidate recorded by the provider mapping decision",
                }
            ]
            if resolvable
            else [],
        ),
        action("REVALIDATE", True),
        *review_actions(),
    ]
    return {
        "problem": humanize(decision.get("reason")),
        "owner": "Canonical fixture resolution",
        "missing_evidence": [] if resolvable else ["A retained provider observation"],
        "auto_recoverable": False,
        "expected_impact": "Links one provider fixture. Recorded observations, decisions and "
        "forecasts are kept.",
        "downstream": "Linked fixtures are requalified for history, forecasts and settlement.",
        "blockers": [] if resolvable else ["No candidate fixture with retained evidence"],
        "actions": actions,
        "recommend": "RESOLVE_DUPLICATE" if resolvable else "REQUEST_EVIDENCE",
    }


def fixture_record_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    resolutions = detail.get("resolutions") or []
    active: dict[str, Any] = next((r for r in reversed(resolutions) if r.get("active")), {})
    status = active.get("resolution_status")
    quarantined = status in {"AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"}
    forecasts = detail.get("published_forecasts", 0)
    return {
        "problem": humanize(
            status or active.get("resolution_reason") or "PROVISIONAL_FIXTURE_IDENTITY"
        ),
        "owner": "Historical integrity (P02) and canonical fixture resolution",
        "missing_evidence": ["Evidence that selects one representative fixture"]
        if quarantined
        else ["A verified provider mapping for this fixture"],
        "auto_recoverable": False,
        "expected_impact": f"{forecasts} published forecasts reference this fixture; they are "
        "preserved.",
        "downstream": "After identity changes, recheck queues history requalification.",
        "blockers": [
            "The history-integrity guard keeps quarantined fixtures out of team history until "
            "one representative is chosen. Resolve the related identity cases first, then "
            "recheck."
        ]
        if quarantined
        else [],
        "actions": [action("REVALIDATE", True), *review_actions()],
        "recommend": "REVALIDATE",
    }


def result_review_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    state, document = detail["state"], detail.get("latest_document") or {}
    open_case = state["open"]
    approvable = [
        {
            "value": {"claim_id": claim["claim_id"]},
            "label": f"{claim['source']}: {claim['home']}–{claim['away']} "
            f"({humanize(claim['score_basis'])[:-1].lower()})",
            "basis": claim["citations"][0]["url"],
        }
        for claim in detail["claims"]
        if claim["authority"] == "OFFICIAL"
        and claim.get("finality") == "FINAL"
        and claim.get("home") is not None
        and claim.get("away") is not None
        and any(citation.get("sha256") for citation in claim.get("citations", []))
    ]
    closed = "This case is closed; registering new evidence reopens it."

    def review(name: str, eligible: bool, blocked: str, **extra: Any) -> dict[str, Any]:
        label, effect = RESULT_REVIEW_ACTIONS[name]
        return action(name, eligible, blocked, label=label, effect=effect, **extra)

    dependents = detail["dependents"]
    history = dependents.get("history") or {}
    return {
        "problem": humanize(document.get("conflict") or _detected_kind(detail)),
        "owner": "Result recovery and history qualification (independent owner review)",
        "missing_evidence": document.get("missing_evidence", []),
        "auto_recoverable": False,
        "expected_impact": (
            f"Served {detail['fixture']['home_score']}–{detail['fixture']['away_score']}; "
            f"history {'eligible' if history.get('eligible') else 'not eligible'}; "
            f"{dependents['published_forecasts']} published forecasts and "
            f"{dependents['external_predictions']} external predictions reference this fixture. "
            "They are preserved."
        ),
        "downstream": "A decision is recorded only. Automatic correction stays paused while the "
        "case is open; an approved different value needs governed recovery under the G2 "
        "operating authorization.",
        "blockers": (
            ["Automatic correction is paused for this fixture until the case is decided."]
            if state["holds_automatic_correction"]
            else []
        )
        + (["New evidence arrived after the last decision."] if state["reopened"] else []),
        "actions": [
            review(
                "APPROVE",
                open_case and bool(approvable),
                closed
                if not open_case
                else "No final official claim with both scores and a checksummed citation.",
                options=approvable,
            ),
            *(
                review(name, open_case, closed)
                for name in ("REJECT", "REQUEST_EVIDENCE", "BLOCK", "DEFER")
            ),
        ],
        "recommend": "REQUEST_EVIDENCE" if open_case and not approvable else None,
    }


def _detected_kind(detail: dict[str, Any]) -> str:
    detected: dict[str, Any] = next(
        (r["evidence"] for r in reversed(detail["revisions"]) if r["origin"] == "DETECTED"), {}
    )
    conflicts = detected.get("conflicts") or []
    return str(conflicts[0]["kind"]) if conflicts else "PROVIDER_CONFLICTS_CLEARED"


def _external_candidate_basis(item: dict[str, Any]) -> str:
    count = item.get("external_prediction_count", 0)
    return f"{humanize(item.get('identity_status'))} {count} retained predictions use this fixture."


def _external_evidence_needed(reason: str, considered: bool) -> list[str]:
    descriptions = {
        "NATIVE_IDENTITY_CONTRADICTED": "Resolve the provider's fixture identity against retained "
        "competition, participants and kickoff evidence.",
        "SETTLEMENT_ASSOCIATION_REVIEW": "Identify the fixture used for the accepted settlement.",
        "SOURCE_EVIDENCE_CONFLICT": "Confirm which fixture reference the source intended.",
        "CANONICAL_IDENTITY_UNRESOLVED": "Verify the fixture or record a proven duplicate.",
        "MULTIPLE_CANDIDATES": "Find retained evidence that distinguishes the candidate fixtures.",
    }
    if reason in descriptions:
        return [descriptions[reason]]
    return [] if considered else ["A retained candidate fixture"]


def external_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    verified = bool(detail.get("verified_association"))
    candidates: dict[str, dict[str, Any]] = {}
    for item in detail.get("candidates") or []:
        if item.get("effective_fixture_id"):
            candidates.setdefault(str(item["effective_fixture_id"]), item)
    decision = detail.get("decision")
    reason = (decision or {}).get("reason") or "NOT_EVALUATED"
    decided = decision is not None
    actions = [
        action(
            "APPROVE",
            not verified and decided and bool(candidates),
            "Already associated" if verified else "No retained candidate fixture",
            label="Confirm prediction fixture",
            effect="Associates this pick with the chosen fixture for settlement. External-only.",
            options=[
                {
                    "value": {"fixture_id": fixture},
                    "label": f"{item.get('home_team')} vs {item.get('away_team')} · "
                    f"{item.get('competition')} · {item.get('kickoff_at')}",
                    "basis": _external_candidate_basis(item),
                }
                for fixture, item in candidates.items()
            ],
        ),
        action(
            "REJECT",
            not verified and decided,
            "Already associated",
            label="Reject proposed fixture",
            effect="Records that no retained candidate is this pick's fixture. External-only.",
        ),
        action(
            "REVALIDATE",
            not verified,
            "Already associated",
            label="Re-run fixture matching",
            effect="Re-runs the matching policy for this pick against current fixtures.",
        ),
    ]
    settlement = detail.get("settlement") or {}
    matched = detail.get("status") == "CONTEXTUAL_MATCH"
    waiting = settlement.get("settlement_state") == "PENDING" and settlement.get(
        "association"
    ) not in {
        None,
        "VERIFIED",
        "CONTEXTUAL_MATCH",
    }
    return {
        "problem": "The external prediction is associated with a fixture."
        if verified and reason != "SOURCE_EVIDENCE_CONFLICT"
        else humanize(reason),
        "owner": "External prediction association and settlement",
        "missing_evidence": _external_evidence_needed(
            reason, bool(candidates or verified or matched)
        ),
        "auto_recoverable": not verified and not decided,
        "expected_impact": "External-only: canonical fixtures, teams and mappings are unchanged. "
        "Internal forecasts are not required.",
        "downstream": "Settlement is refreshed after association. Current settlement: "
        + humanize(settlement.get("settlement_state") or "NOT_SETTLED"),
        # The exact settlement block and the path that clears it.
        "blockers": [
            f"Settlement waits for: {humanize(settlement['association'])} Resolve the "
            "association here; settlement then refreshes automatically."
        ]
        if waiting
        else [],
        "actions": actions,
        # A policy match is already associated and settleable; confirming it is optional.
        "recommend": None
        if verified or matched
        else "APPROVE"
        if len(candidates) == 1 and decided
        else "REVALIDATE",
    }


def file_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    passed = (detail.get("verification") or {}).get("status") == "PASS"
    files = detail.get("registered_files") or []
    actions = [
        action("VERIFY", True),
        action(
            "RECOVER",
            not passed and bool(files),
            "The registered bytes are intact" if passed else "No registered target to restore",
            fields=["recovery_path"],
            options=[
                {
                    "value": {"target_path": item["path"]},
                    "label": f"{item.get('kind', 'File').replace('_', ' ').title()}: "
                    f"{item['path']}",
                    "basis": "Registered path and checksum",
                }
                for item in files
                if item.get("path")
            ],
        ),
        action(
            "EXCLUDE",
            not passed,
            "The registered bytes are intact",
            options=[
                {
                    "value": {"exclusion_scope": detail.get("case_key", "")},
                    "label": "This case only",
                    "basis": "Exact case scope",
                }
            ],
        ),
        *review_actions(),
    ]
    datasets = detail.get("dependent_datasets") or []
    return {
        "problem": "The registered bytes are intact."
        if passed
        else humanize((detail.get("verification") or {}).get("reason")),
        "owner": "Retained file and dataset recovery",
        "missing_evidence": []
        if passed
        else ["Retained bytes that exactly match the registered checksum and size"],
        "auto_recoverable": False,
        "expected_impact": f"{len(datasets)} dependent datasets.",
        "downstream": "Recovered bytes are published by the file-recovery worker and verified "
        "again. A rebuilt dataset needs a new immutable version.",
        "blockers": [] if passed else [humanize((detail.get("verification") or {}).get("reason"))],
        "actions": actions,
        "recommend": "VERIFY" if passed else "RECOVER" if files else "REQUEST_EVIDENCE",
    }


def alignment_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    """Why a proposed provider competition is not mapped, and what would prove it."""
    conflicting = detail.get("status") == "CONTRADICTORY"
    evidence = detail.get("evidence") or {}
    missing = (
        ["One MatchForge competition whose verified schedule this competition agrees with"]
        if conflicting
        else [
            f"At least {evidence.get('min_competition_fixtures', 5)} fixtures aligned on kickoff, "
            "orientation and opponent with verified fixtures"
        ]
    )
    return {
        "problem": humanize(detail.get("reason")),
        "owner": "Schedule corroboration",
        "missing_evidence": missing,
        "auto_recoverable": not conflicting,
        "expected_impact": "Every Soccerway backfill run rechecks it against retained evidence; "
        "a proven alignment is admitted and its retained finals are applied.",
        "downstream": "Names only proposed this competition; nothing is mapped or settled until "
        "schedules prove it.",
        "blockers": [humanize(detail.get("reason"))],
        "actions": [],
        "recommend": None,
    }


def parity_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    status = detail.get("status")
    return {
        "problem": humanize(detail.get("reason")),
        "owner": "Migration parity",
        "missing_evidence": []
        if status == "PASS"
        else ["A complete production-scope comparison with every difference dispositioned"],
        "auto_recoverable": False,
        "expected_impact": "Rechecks retained evidence only. Cutover readiness does not change.",
        "downstream": "None. A recheck never establishes full parity.",
        "blockers": ([] if status == "PASS" else [humanize(detail.get("reason"))])
        + [f"Depends on: {humanize(item)}" for item in detail.get("dependencies") or []],
        "actions": [action("RECHECK_PARITY", True)],
        "recommend": "RECHECK_PARITY",
    }


def stage_guidance(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    isolated = detail.get("environment") == "ISOLATED"
    order = detail.get("order")
    why_not = (
        "Rehearsals need a disposable isolated database; this is the operating database"
        if not isolated
        else "No qualified replacement is wired for this stage"
    )
    return {
        "problem": humanize(detail.get("reason")),
        "owner": "Migration stage controls",
        "missing_evidence": [
            "Complete production parity",
            "Upstream stages cut over",
            "Separate owner acceptance",
        ],
        "auto_recoverable": False,
        "expected_impact": "Production stays on the legacy route.",
        "downstream": "A rehearsal is evidence only; it is never acceptance.",
        "blockers": [
            "Production switching is blocked until complete production parity, upstream "
            "stages are cut over, a qualified runtime binding exists and the owner "
            "separately accepts the stage."
        ],
        "actions": [
            action("REHEARSE_STAGE", bool(detail.get("rehearsal_available")), why_not),
            action("ROLLBACK_STAGE", isolated and order == 8, why_not),
            action(
                "SWITCH_STAGE",
                False,
                "Production switching is prohibited until complete parity, upstream cutover "
                "and separate owner acceptance",
            ),
        ],
        "recommend": "REHEARSE_STAGE",
    }
