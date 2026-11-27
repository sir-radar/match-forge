"""Disputed official results as durable Admin review cases (issue #392).

The database owns detection: ``football.refresh_result_review`` runs on every
durable final observation and every fixture result change, and opens or revises
one case per fixture (``product_result_review_cases``). External evidence, such
as an organizer ruling found by an audit, is registered here with its claims,
citations and missing proof. Owner decisions are ordinary Resolution Center
review events bound to the evidence hash they reviewed, so new evidence reopens
a case and a stale replay of decided evidence does not.

A case never writes a score, history row, settlement or projection. While it is
open, the automatic history correction skips the fixture. An approved fact that
differs from the served score is corrected only through governed recovery under
the G2 operating authorization.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.resolution_errors import case_not_found

OPEN_STATUSES = ("NEEDS_ADMIN_REVIEW", "EVIDENCE_REQUESTED", "DEFERRED", "HELD")
ACTIONS = ("APPROVE", "REJECT", "REQUEST_EVIDENCE", "BLOCK", "DEFER")
AUTHORITIES = {"OFFICIAL", "SECONDARY"}
SCORE_BASES = {
    "REGULATION_90",
    "EXTRA_TIME",
    "PENALTY_SHOOTOUT",
    "ON_FIELD_AT_STOPPAGE",
    "AWARDED",
    "UNKNOWN",
}
FINALITY = {"FINAL", "APPEALABLE", "UNDER_APPEAL", "PRELIMINARY", "UNKNOWN"}
CONFLICTS = {
    "OFFICIAL_RECORD_CONFLICT",
    "SCORE_BASIS_CONFLICT",
    "APPEAL_PENDING",
    "IDENTITY_UNVERIFIED",
    "SUPERSEDING_OFFICIAL_REVISION",
}
SUBMITTER = re.compile(r"(agent|owner):[A-Za-z0-9._-]{1,64}")
SHA256 = re.compile(r"[a-f0-9]{64}")

# Rows for the Results tab. Closed cases stay in History and appear in the list
# only when their status is selected explicitly.
REVIEW_ROWS = """
    SELECT s.case_key,'result_review' AS kind,s.fixture_id,
           home.name||' vs '||away.name AS name,comp.name AS competition,f.kickoff_at,
           f.status AS fixture_status,f.identity_status,
           coalesce(registered.conflict,detected.conflict,'RESULT_CONFLICT') AS recovery_reason,
           coalesce(detected.providers,'{}') AS providers,NULL::boolean AS routed,
           NULL::text[] AS outcomes,s.revised_at AS last_checked_at,
           NULL::timestamptz AS next_check_at,
           jsonb_build_object('reopened',s.reopened,'decision',s.decision_action,
               'holds_automatic_correction',s.holds_automatic_correction) AS detail,
           NULL::uuid AS running_run_id,s.status,s.open
    FROM football.product_result_review_status s
    JOIN football.product_fixtures f ON f.fixture_id=s.fixture_id
    JOIN football.product_teams home ON home.team_id=f.home_team_id
    JOIN football.product_teams away ON away.team_id=f.away_team_id
    JOIN football.product_competitions comp ON comp.competition_id=f.competition_id
    LEFT JOIN LATERAL (
        SELECT r.evidence->>'conflict' AS conflict FROM football.product_result_review_revisions r
        WHERE r.case_id=s.case_id AND r.origin='REGISTERED'
        ORDER BY r.recorded_at DESC,r.revision_id DESC LIMIT 1) registered ON true
    LEFT JOIN LATERAL (
        SELECT (SELECT array_agg(DISTINCT item->>'provider' ORDER BY item->>'provider')
                FROM jsonb_array_elements(r.evidence->'conflicts') item) AS providers,
               r.evidence->'conflicts'->0->>'kind' AS conflict
        FROM football.product_result_review_revisions r
        WHERE r.case_id=s.case_id AND r.origin='DETECTED'
        ORDER BY r.recorded_at DESC,r.revision_id DESC LIMIT 1) detected ON true
"""

_CANDIDATES = """
SELECT fixture_id FROM football.product_result_disputes
UNION
SELECT DISTINCT o.canonical_fixture_id FROM football.product_provider_fixture_observations o
 WHERE o.canonical_fixture_id IS NOT NULL
   AND o.canonical_status IN ('AWARDED','ABANDONED','CANCELLED')
UNION
SELECT fixture_id FROM football.product_fixtures
 WHERE status IN ('AWARDED','ABANDONED','CANCELLED')
UNION
SELECT fixture_id FROM football.product_result_review_cases
ORDER BY 1
"""


def _text(value: Any, name: str, limit: int, *, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{name} must be a nonempty string of at most {limit} characters")
    return value.strip()


def _score(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 99:
        raise ValueError(f"{name} must be a goal count or null")
    return value


def _citation(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {"url", "title", "sha256", "retrieved_at"}:
        raise ValueError("a citation has url, title, sha256 and retrieved_at only")
    url = _text(value.get("url"), "citation url", 1000)
    if not cast(str, url).startswith("https://"):
        raise ValueError("citation url must use https")
    checksum = value.get("sha256")
    if checksum is not None and not (isinstance(checksum, str) and SHA256.fullmatch(checksum)):
        raise ValueError("citation sha256 must be 64 lowercase hex characters")
    return {
        "url": url,
        "title": _text(value.get("title"), "citation title", 300, required=False),
        "sha256": checksum,
        "retrieved_at": _text(value.get("retrieved_at"), "retrieved_at", 40, required=False),
    }


def _claim(value: Any) -> dict[str, Any]:
    allowed = {
        "claim_id",
        "source",
        "authority",
        "home",
        "away",
        "score_basis",
        "finality",
        "effective_at",
        "note",
        "citations",
    }
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError(f"a claim has only {', '.join(sorted(allowed))}")
    claim_id = _text(value.get("claim_id"), "claim_id", 64)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", cast(str, claim_id)) or claim_id == "served":
        raise ValueError("claim_id must be a lowercase slug other than 'served'")
    for field, allowed_values in (
        ("authority", AUTHORITIES),
        ("score_basis", SCORE_BASES),
        ("finality", FINALITY),
    ):
        if value.get(field) not in allowed_values:
            raise ValueError(f"{field} must be one of {', '.join(sorted(allowed_values))}")
    citations = value.get("citations")
    if not isinstance(citations, list) or not citations or len(citations) > 20:
        raise ValueError("each claim needs one to twenty citations")
    return {
        "claim_id": claim_id,
        "source": _text(value.get("source"), "source", 200),
        "authority": value["authority"],
        "home": _score(value.get("home"), "home"),
        "away": _score(value.get("away"), "away"),
        "score_basis": value["score_basis"],
        "finality": value["finality"],
        "effective_at": _text(value.get("effective_at"), "effective_at", 40, required=False),
        "note": _text(value.get("note"), "note", 1000, required=False),
        "citations": [_citation(item) for item in citations],
    }


def validate_evidence(value: Any) -> dict[str, Any]:
    """Normalize one registered evidence document or raise ``ValueError``."""
    allowed = {
        "summary",
        "conflict",
        "claims",
        "missing_evidence",
        "authority_scope",
        "native_crosswalk",
        "dependent_consumers",
        "references",
    }
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError(f"evidence has only {', '.join(sorted(allowed))}")
    if value.get("conflict") not in CONFLICTS:
        raise ValueError(f"conflict must be one of {', '.join(sorted(CONFLICTS))}")
    claims = value.get("claims")
    if not isinstance(claims, list) or not 1 <= len(claims) <= 20:
        raise ValueError("evidence needs one to twenty claims")
    normalized = [_claim(item) for item in claims]
    if len({claim["claim_id"] for claim in normalized}) != len(normalized):
        raise ValueError("claim_id values must be unique within a document")
    lists = {}
    for field, limit in (("missing_evidence", 500), ("references", 300)):
        items = value.get(field, [])
        if not isinstance(items, list) or len(items) > 30:
            raise ValueError(f"{field} must be a list of at most 30 strings")
        lists[field] = [_text(item, field, limit) for item in items]
    consumers = value.get("dependent_consumers", {})
    if not isinstance(consumers, dict) or any(
        type(count) is not int or count < 0 for count in consumers.values()
    ):
        raise ValueError("dependent_consumers maps a consumer name to a count")
    return {
        "summary": _text(value.get("summary"), "summary", 1000),
        "conflict": value["conflict"],
        "claims": normalized,
        "authority_scope": _text(
            value.get("authority_scope"), "authority_scope", 500, required=False
        ),
        "native_crosswalk": _text(
            value.get("native_crosswalk"), "native_crosswalk", 500, required=False
        ),
        "dependent_consumers": consumers,
        **lists,
    }


def lock_case(connection: Connection[Any], fixture_id: UUID) -> None:
    """Serialize a decision or official correction with evidence registration."""
    connection.execute(
        "SELECT case_id FROM football.product_result_review_cases WHERE fixture_id=%s FOR UPDATE",
        (fixture_id,),
    )


def register(
    connection: Connection[Any], fixture_id: UUID, evidence: Any, submitted_by: str
) -> UUID | None:
    """Record one evidence document; return its revision ID, or ``None`` if already recorded."""
    if not SUBMITTER.fullmatch(submitted_by):
        raise ValueError("submitted_by must be agent:<name> or owner:<id>")
    document = validate_evidence(evidence)
    row = connection.execute(
        "SELECT football.register_result_review_evidence(%s,%s,%s)",
        (fixture_id, Jsonb(document), submitted_by),
    ).fetchone()
    return cast(UUID | None, row[0] if row else None)


def seed_cases(path: Path) -> list[tuple[UUID, dict[str, Any]]]:
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("version") != 1 or set(data) != {"version", "cases"}:
        raise ValueError("expected {version: 1, cases: [...]}")
    cases = []
    for case in data["cases"]:
        if not isinstance(case, dict) or set(case) != {"fixture_id", "evidence"}:
            raise ValueError("each case has fixture_id and evidence")
        cases.append((UUID(case["fixture_id"]), validate_evidence(case["evidence"])))
    return cases


def register_file(connection: Connection[Any], path: Path, submitted_by: str) -> dict[str, Any]:
    """Register every case in a seed file in one transaction; rerunning adds nothing."""
    added: list[str] = []
    unchanged: list[str] = []
    with connection.transaction():
        for fixture, evidence in seed_cases(path):
            revision = register(connection, fixture, evidence, submitted_by)
            (added if revision else unchanged).append(str(fixture))
    return {"registered": added, "already_recorded": unchanged}


def preview_seed_cases(connection: Connection[Any], path: Path) -> dict[str, bool]:
    """Check exact evidence hashes and fixture existence without registering a case."""
    return {
        str(fixture): _seed_recorded(connection, fixture, evidence)
        for fixture, evidence in seed_cases(path)
    }


def _seed_recorded(connection: Connection[Any], fixture: UUID, evidence: dict[str, Any]) -> bool:
    row = connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM football.product_result_review_cases c
            JOIN football.product_result_review_revisions r USING (case_id)
            WHERE c.fixture_id=f.fixture_id AND r.origin='REGISTERED'
              AND r.evidence_sha256=football.result_review_sha256(%s)
        )
        FROM football.product_fixtures f WHERE f.fixture_id=%s
        """,
        (Jsonb(evidence), fixture),
    ).fetchone()
    if row is None:
        raise ValueError(f"Result review seed references missing fixture {fixture}.")
    return row[0] is True


def reconcile(connection: Connection[Any]) -> dict[str, int]:
    """Bring every case up to date with current provider evidence; idempotent."""
    counts = {"OPENED": 0, "REVISED": 0, "UNCHANGED": 0}
    with connection.transaction():
        fixtures = [row[0] for row in connection.execute(_CANDIDATES).fetchall()]
        for fixture_id in fixtures:
            row = connection.execute(
                "SELECT football.refresh_result_review(%s)", (fixture_id,)
            ).fetchone()
            counts[str(row[0]) if row else "UNCHANGED"] += 1
    return counts


def _claims(detected: dict[str, Any] | None, registered: list[dict[str, Any]]) -> list[Any]:
    served = (detected or {}).get("served") or {}
    claims: dict[str, dict[str, Any]] = {}
    for item in (detected or {}).get("conflicts", []):
        claims[f"provider:{item['provider']}"] = {
            "claim_id": f"provider:{item['provider']}",
            "source": item["provider"],
            "authority": "SECONDARY",
            "home": item.get("home"),
            "away": item.get("away"),
            "score_basis": item.get("score_basis"),
            "status": item.get("status"),
            "provider_match_id": item.get("provider_match_id"),
            "snapshot_id": item.get("snapshot_id"),
            "observed_at": item.get("observed_at"),
            "citations": [],
        }
    # Later documents supersede an earlier claim with the same ID.
    for revision in registered:
        for claim in revision["evidence"]["claims"]:
            claims[claim["claim_id"]] = {**claim, "revision_id": revision["revision_id"]}
    return [{"claim_id": "served", "source": "MatchForge", "authority": "SERVED", **served}] + list(
        claims.values()
    )


def detail(connection: Connection[Any], key: str) -> dict[str, Any]:
    fixture_id = UUID(key.split(":", 1)[1])
    row = connection.execute(
        """SELECT to_jsonb(s),jsonb_build_object(
               'fixture_id',f.fixture_id,'name',home.name||' vs '||away.name,
               'competition',comp.name,'competition_id',f.competition_id,
               'season_id',m.season_id,'kickoff_at',f.kickoff_at,'status',f.status,
               'home_score',f.home_score,'away_score',f.away_score,
               'score_basis',f.result_score_basis,'identity_status',f.identity_status)
           FROM football.product_result_review_status s
           JOIN football.product_fixtures f ON f.fixture_id=s.fixture_id
           JOIN football.matches m ON m.id=f.fixture_id
           JOIN football.product_teams home ON home.team_id=f.home_team_id
           JOIN football.product_teams away ON away.team_id=f.away_team_id
           JOIN football.product_competitions comp ON comp.competition_id=f.competition_id
           WHERE s.fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    if row is None:
        raise case_not_found("result review case not found")
    state, fixture = row
    revisions = [
        r[0]
        for r in connection.execute(
            """SELECT jsonb_build_object('revision_id',revision_id,'origin',origin,
                   'evidence',evidence,'evidence_sha256',evidence_sha256,
                   'case_sha256',case_sha256,'submitted_by',submitted_by,
                   'recorded_at',recorded_at)
               FROM football.product_result_review_revisions WHERE case_id=%s
               ORDER BY recorded_at,revision_id""",
            (state["case_id"],),
        )
    ]
    detected = next((r["evidence"] for r in reversed(revisions) if r["origin"] == "DETECTED"), None)
    registered = [r for r in revisions if r["origin"] == "REGISTERED"]
    return {
        "case_key": key,
        "status": state["status"],
        "state": state,
        "fixture": fixture,
        "claims": _claims(detected, registered),
        "latest_document": registered[-1]["evidence"] if registered else None,
        "submitters": sorted({r["submitted_by"] for r in registered}),
        "revisions": revisions,
        "dependents": _dependents(connection, fixture_id),
    }


def _dependents(connection: Connection[Any], fixture_id: UUID) -> dict[str, Any]:
    row = connection.execute(
        """SELECT (SELECT jsonb_build_object('eligible',eligible,'home',home_goals,
                      'away',away_goals,'reason',reason)
                   FROM football.product_match_history_decisions WHERE fixture_id=%(f)s
                   ORDER BY decided_at DESC,decision_id DESC LIMIT 1),
                  (SELECT count(*) FROM football.product_forecasts WHERE fixture_id=%(f)s),
                  (SELECT count(*) FROM football.external_prediction_effective
                   WHERE effective_fixture_id=%(f)s),
                  (SELECT count(*) FROM football.product_result_quarantines
                   WHERE fixture_id=%(f)s AND released_at IS NULL)""",
        {"f": fixture_id},
    ).fetchone()
    assert row is not None
    return {
        "history": row[0],
        "published_forecasts": row[1],
        "external_predictions": row[2],
        "open_result_quarantines": row[3],
    }


def qualify(request: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """Preconditions for an owner decision; independence is checked again at apply."""
    action = request["action"]
    if action not in ACTIONS:
        raise ValueError("action is not supported for a result review")
    if case["status"] not in OPEN_STATUSES:
        raise ValueError("this case is closed; registering new evidence reopens it")
    if action != "APPROVE":
        return {"status": "QUALIFIED", "reason": "REVIEW_DECISION_ONLY_NO_RESULT_WRITE"}
    wanted = request.get("candidate", {}).get("claim_id")
    claim = next((c for c in case["claims"] if c["claim_id"] == wanted), None)
    if claim is None:
        raise ValueError("select one current claim to approve")
    if claim["authority"] != "OFFICIAL":
        raise ValueError("only an official claim can be approved as the verified result")
    if claim.get("finality") != "FINAL":
        raise ValueError("an appealable, preliminary or unknown-finality claim cannot be approved")
    if claim.get("home") is None or claim.get("away") is None:
        raise ValueError("the approved claim must state both scores")
    if not any(citation.get("sha256") for citation in claim["citations"]):
        raise ValueError("the approved claim needs a citation with a retained-evidence checksum")
    return {"status": "QUALIFIED", "reason": "VERIFIED_OFFICIAL_CLAIM", "claim": claim}


def decide(prepared: dict[str, Any], actor: str) -> dict[str, Any]:
    """The recorded result of an owner decision. Nothing outside the event is written."""
    case = prepared["detail"]
    if actor in case["submitters"]:
        raise ValueError("an independent reviewer must decide; the evidence submitter cannot")
    claim = prepared["qualification"].get("claim")
    served = case["fixture"]
    approved = (
        {
            "claim_id": claim["claim_id"],
            "home": claim["home"],
            "away": claim["away"],
            "score_basis": claim["score_basis"],
        }
        if claim
        else None
    )
    differs = approved is not None and (approved["home"], approved["away"]) != (
        served["home_score"],
        served["away_score"],
    )
    return {
        "status": "RECORDED",
        "case_sha256": case["state"]["case_sha256"],
        "revision_id": case["state"]["revision_id"],
        "approved": approved,
        "domain_mutated": False,
        "downstream_status": (
            "CORRECTION_REQUIRES_GOVERNED_RECOVERY; NOT_APPLIED" if differs else "NO_RESULT_CHANGE"
        ),
    }
