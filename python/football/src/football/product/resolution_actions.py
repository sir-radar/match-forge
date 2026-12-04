"""Preview, approve and recheck each decision against existing domain qualification."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from psycopg import Connection

from football.product import result_review
from football.product.domain import sha256_json
from football.product.identity_admission import RetainedIdentityVerifier, admit_reviewed_mapping
from football.product.identity_correction import (
    TeamIdentityCorrection,
    correct_team_identity,
    qualify_team_correction,
)
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.resolution_cases import append_event, case_detail, latest_review
from football.product.resolution_dispositions import require_not_terminal
from football.product.resolution_external import (
    apply_external,
    external_case_evidence,
    qualify_external,
)
from football.product.resolution_files import enqueue_file_recovery, recovery_plan
from football.product.resolution_parity import enqueue_parity
from football.product.resolution_recovery import enqueue_recovery
from football.product.resolution_stages import STAGE_LOCK, enqueue_stage, qualify_stage
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    LockClass,
    LockRequest,
    acquire_locks,
)

REVIEW_ACTIONS = {"REJECT", "REQUEST_EVIDENCE", "BLOCK", "DEFER"}


def correction_request(key: UUID, candidate: dict[str, Any]) -> TeamIdentityCorrection:
    if candidate.get("orientation") not in {"HOME", "AWAY"}:
        raise ValueError("correction requires HOME or AWAY orientation")
    return TeamIdentityCorrection(
        key,
        UUID(candidate["target_mapping_id"]),
        UUID(candidate["original_decision_id"]),
        UUID(candidate["fixture_registration_id"]),
        candidate["orientation"],
    )


def preview(
    connection: Connection[Any],
    root: Path,
    request: dict[str, Any],
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    detail = case_detail(connection, root, request["case_key"], verifier)
    # Guidance is presentation; previews, approvals and audit events bind evidence only.
    detail.pop("guidance", None)
    action = request["action"]
    if request["case_key"].split(":", 1)[0] not in {
        "team",
        "competition",
        "fixture",
        "fixture_record",
        "resource",
        "dataset",
        "parity",
        "stage",
        "external_prediction",
        "result_review",
    }:
        raise ValueError("unsupported resolution case")
    qualification: dict[str, Any] = {"status": "QUALIFIED", "reason": "REVIEW_WORKFLOW_ONLY"}
    own_qualifier = request["case_key"].startswith(("external_prediction:", "result_review:"))
    if (
        action == "REJECT"
        and not own_qualifier
        and not any(
            item["mapping_id"] == request.get("candidate", {}).get("target_mapping_id")
            for item in detail.get("candidates", [])
        )
    ):
        qualification = {"status": "BLOCKED", "reason": "Select an exact retained candidate"}
    if (
        own_qualifier
        or action not in REVIEW_ACTIONS
        or request["case_key"].startswith(("stage:", "parity:"))
    ):
        try:
            qualification = qualify_action(connection, root, request, detail, verifier)
        except (ValueError, OSError) as error:
            qualification = {"status": "BLOCKED", "reason": str(error)}
    result = {
        "case_key": request["case_key"],
        "action": action,
        "detail": detail,
        "candidate": request.get("candidate", {}),
        "reason": request["reason"],
        "qualification": qualification,
        "allowed": qualification["status"] == "QUALIFIED",
        "downstream_status": "NOT_APPLIED",
        "approval_required": True,
    }
    evidence = result
    if action == "RESOLVE_DUPLICATE" and request["case_key"].startswith("fixture:"):
        evidence = duplicate_approval_evidence(result)
    elif request["case_key"].startswith("external_prediction:"):
        evidence = {**result, "detail": external_case_evidence(detail)}
    result["evidence_version"] = sha256_json(evidence)
    return result


def duplicate_approval_evidence(prepared: dict[str, Any]) -> dict[str, Any]:
    """Bind the retained evidence and decision, independent of polling and batch telemetry."""
    detail = dict(prepared["detail"])
    # The detail digest includes presentation fields, so hash the filtered detail itself.
    detail.pop("evidence_version", None)
    if detail["observation"] is not None:
        detail["observation"] = {
            key: value
            for key, value in detail["observation"].items()
            if key not in {"last_fetched_at", "cache_expires_at", "stale_after"}
        }
    qualification = dict(prepared["qualification"])
    if "proof" in qualification:
        qualification["proof"] = {
            key: value
            for key, value in qualification["proof"].items()
            if key != "source_bytes_verified"
        }
    return {**prepared, "detail": detail, "qualification": qualification}


def qualify_action(
    connection: Connection[Any],
    root: Path,
    request: dict[str, Any],
    detail: dict[str, Any],
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    action, kind = request["action"], request["case_key"].split(":", 1)[0]
    candidate = request.get("candidate", {})
    if kind == "external_prediction":
        return qualify_external(request, detail)
    if kind not in {"team", "competition", "fixture", "fixture_record"}:
        return qualify_operation(connection, root, request, detail)
    if action == "REVALIDATE":
        return {"status": "QUALIFIED", "reason": "RECHECK_ONLY_NO_NEW_ADMISSION"}
    if kind == "fixture" and action == "RESOLVE_DUPLICATE":
        _, provider, identifier = request["case_key"].split(":", 2)
        proof = OperationalProviderSync(
            connection, root, provider_code=provider
        ).preview_reviewed_mapping(
            identifier,
            UUID(candidate["fixture_id"]),
            source_snapshot_id=UUID(candidate["source_snapshot_id"]),
            verifier=verifier,
        )
        return {"status": "QUALIFIED", "reason": "EXISTING_REVIEWED_FIXTURE_RULES", "proof": proof}
    if kind not in {"team", "competition"}:
        raise ValueError("action is not supported for this case")
    if action == "CORRECT" and kind == "team":
        return qualify_team_correction(
            connection,
            root,
            correction_request(UUID(request["case_key"].split(":", 1)[1]), candidate),
            verifier=verifier,
        )
    if action == "QUARANTINE":
        return {"status": "QUALIFIED", "reason": "WITHDRAW_CURRENT_TRUST_PROSPECTIVELY"}
    if action != "APPROVE":
        raise ValueError("action is not supported for this mapping")
    if detail.get("mapping_closed_at") is not None:
        raise ValueError("closed mapping requires qualified linked reconstruction")
    allowed = detail["decision"]["disposition"] in {"ORIGIN_ANCHOR", "CROSSWALK"}
    return {
        "status": "QUALIFIED" if allowed else "BLOCKED",
        "reason": detail["decision"]["reason"],
        "decision": detail["decision"],
    }


def qualify_operation(
    connection: Connection[Any], root: Path, request: dict[str, Any], detail: dict[str, Any]
) -> dict[str, Any]:
    kind = request["case_key"].split(":", 1)[0]
    if kind == "result_review":
        return result_review.qualify(request, detail)
    if kind == "stage":
        return qualify_stage(request, detail)
    if kind == "parity" and request["action"] == "RECHECK_PARITY":
        require_capability(connection, "resolution_parity_work")
        return {
            "status": "QUALIFIED",
            "reason": "READ_ONLY_DIAGNOSTICS_AND_RETAINED_PARITY_RECHECK",
        }
    if kind in {"resource", "dataset"}:
        if request["action"] == "RECOVER":
            require_capability(connection, "resolution_file_recovery_work")
        return qualify_data(root, request, detail)
    raise ValueError("unsupported control action")


def require_capability(connection: Connection[Any], table: str) -> None:
    row = connection.execute("SELECT to_regclass(%s)", ("football." + table,)).fetchone()
    if not row or row[0] is None:
        raise ValueError(
            f"Recovery capability unavailable: football.{table}; "
            "deploy the required migration before queueing work"
        )


def qualify_data(root: Path, request: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    action = request["action"]
    if action == "VERIFY":
        return {
            "status": "QUALIFIED",
            "reason": "RECHECK_ORIGINAL_EVIDENCE_ONLY",
            "verification": detail["verification"],
        }
    if action == "RECOVER":
        return {
            "status": "QUALIFIED",
            "reason": "EXACT_REGISTERED_BYTES_ONLY",
            "plan": recovery_plan(root, detail, request.get("candidate", {})),
        }
    if action == "EXCLUDE":
        if request.get("candidate", {}).get("exclusion_scope") != request["case_key"]:
            raise ValueError("exclusion must name this exact case; no parity exception is granted")
        return {
            "status": "QUALIFIED",
            "reason": "CASE_SCOPE_ONLY; FULL_DATA_PARITY_REMAINS_BLOCKED",
            "accepted_scope": request["case_key"],
            "dependent_datasets": detail.get("dependent_datasets", []),
            "verification": detail["verification"],
        }
    raise ValueError("unsupported missing-data action")


def _quarantine(connection: Connection[Any], detail: dict[str, Any]) -> None:
    admission = detail.get("admission")
    if not admission or admission["disposition"] == "REVOKED":
        return
    connection.execute(
        """INSERT INTO football.product_identity_admissions
           (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,disposition,
            reason,source_snapshot_id,source_observed_at,evidence,evidence_sha256,
            corrects_decision_id,target_mapping_id)
           SELECT entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,'REVOKED',
                  'OPERATOR_REVOKED',source_snapshot_id,source_observed_at,evidence,evidence_sha256,
                  corrects_decision_id,target_mapping_id
           FROM football.product_identity_admissions WHERE decision_id=%s""",
        (admission["decision_id"],),
    )


def apply_domain(
    connection: Connection[Any],
    root: Path,
    request: dict[str, Any],
    prepared: dict[str, Any],
    verifier: RetainedIdentityVerifier | None = None,
    actor: str = "",
) -> dict[str, Any]:
    kind, identifier = request["case_key"].split(":", 1)
    action = request["action"]
    detail = prepared["detail"]
    if kind in {"resource", "dataset", "parity", "stage"}:
        return {
            "status": "QUEUED" if action == "RECOVER" else "RECORDED",
            "case_status": detail["status"],
            "domain_mutated": False,
            "accepted_scope": request["case_key"] if action == "EXCLUDE" else None,
            "verification": detail.get("verification", {"status": detail["status"]}),
            "parity_status": "RECHECK_REQUIRED; DISPOSITION_IS_NOT_FULL_DATA_PARITY",
        }
    if kind == "external_prediction":
        return apply_external(connection, request, actor)
    if kind == "result_review":
        return result_review.decide(prepared, actor)
    if action in REVIEW_ACTIONS or action == "REVALIDATE":
        return {
            "status": "RECORDED",
            "case_status": detail["status"],
            "domain_mutated": False,
            "downstream_status": "NOT_REQUESTED",
        }
    if action == "QUARANTINE":
        _quarantine(connection, detail)
        return {"status": "QUARANTINED", "downstream_status": "DOMAIN_HISTORY_REQUALIFIED"}
    if action == "CORRECT":
        result = correct_team_identity(
            connection,
            root,
            correction_request(UUID(identifier), request["candidate"]),
            reviewed_revalidation=True,
            verifier=verifier,
        )
    elif action == "APPROVE":
        result = admit_reviewed_mapping(
            connection,
            root,
            cast(Literal["team", "competition"], kind),
            UUID(identifier),
            verifier=verifier,
        )
    elif action == "RESOLVE_DUPLICATE":
        provider, native = identifier.split(":", 1)
        candidate = request["candidate"]
        OperationalProviderSync(connection, root, provider_code=provider).apply_reviewed_mapping(
            native,
            UUID(candidate["fixture_id"]),
            source_snapshot_id=UUID(candidate["source_snapshot_id"]),
            verifier=verifier,
        )
        result = {"fixture_id": candidate["fixture_id"], "status": "RESOLVED"}
    else:
        raise ValueError("unsupported action")
    return {
        "status": "APPLIED",
        "decision": result,
        "downstream_status": "RECONCILIATION_REQUIRED; EXISTING_REFRESH_QUEUES_OWN_REFRESH",
    }


def apply_one(
    connection: Connection[Any], root: Path, request: dict[str, Any], actor: str
) -> dict[str, Any]:
    if request.get("approved") is not True:
        raise ValueError("explicit operator approval is required")
    request_hash = sha256_json({"request": request, "actor": actor})
    previous = replayed_decision(connection, request["request_id"], request_hash)
    if previous:
        return previous
    verifier = RetainedIdentityVerifier(root)
    prepared = preview(connection, root, request, verifier)
    verifier.seal()
    with connection.transaction():
        control = LockRequest(LockClass.CONTROL, "resolution:" + request["case_key"])
        acquire_locks(
            connection,
            (control, STAGE_LOCK) if request["case_key"].startswith("stage:") else (control,),
        )
        previous = replayed_decision(connection, request["request_id"], request_hash)
        if previous:
            return previous
        require_not_terminal(connection, request["case_key"])
        # Domain owners acquire the same identity lock; stale previews cannot slip between checks.
        if request["case_key"].split(":", 1)[0] in {"team", "competition", "fixture"}:
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        if request["case_key"].startswith("result_review:"):
            result_review.lock_case(connection, UUID(request["case_key"].split(":", 1)[1]))
        current = recheck_preview(connection, root, request, prepared, verifier)
        if current["evidence_version"] != request["evidence_version"]:
            raise ValueError("evidence or review changed; preview again before approval")
        if not current["allowed"]:
            raise ValueError("backend qualification blocked this action")
        result = apply_domain(connection, root, request, current, verifier, actor)
        # Serialize domain datetime values before storing the workflow result.
        result = json_safe(result)
        # External associations refresh through their own settlement queue. A result
        # review records a decision only; corrections run through governed recovery.
        recovering = not request["case_key"].startswith(
            ("external_prediction:", "result_review:")
        ) and request["action"] in {
            "APPROVE",
            "CORRECT",
            "QUARANTINE",
            "RESOLVE_DUPLICATE",
            "REVALIDATE",
        }
        if recovering:
            result["downstream_status"] = "QUEUED; EXISTING_REFRESH_QUEUES_OWN_PUBLICATION"
            result["recovery_request_id"] = request["request_id"]
        event = append_event(
            connection, request, actor, request_hash, {"preview": current, "result": result}
        )
        enqueue_followup(connection, request, current, recovering)
        return event


def json_safe(value: dict[str, Any]) -> dict[str, Any]:
    import json

    return cast(dict[str, Any], json.loads(json.dumps(value, default=str)))


def replayed_decision(
    connection: Connection[Any], request_id: str, request_hash: str
) -> dict[str, Any] | None:
    previous = connection.execute(
        "SELECT request_sha256,to_jsonb(e) FROM football.resolution_review_events e "
        "WHERE request_id=%s",
        (request_id,),
    ).fetchone()
    if previous and previous[0] != request_hash:
        raise ValueError("request ID is already bound to different approved inputs")
    return cast(dict[str, Any], previous[1]) if previous else None


def recheck_preview(
    connection: Connection[Any],
    root: Path,
    request: dict[str, Any],
    prepared: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> dict[str, Any]:
    if not request["case_key"].startswith(("resource:", "dataset:", "parity:", "stage:")):
        return preview(connection, root, request, verifier)
    # Registrations are immutable. Read bytes before coordination; the durable worker also
    # checks them before exclusive publication. Only review metadata needs a control lock.
    review = latest_review(connection, request["case_key"])
    latest = {k: v for k, v in review.items() if k != "detail"} if review else None
    if latest != prepared["detail"]["latest_review"]:
        raise ValueError("review changed; preview again before approval")
    if request["case_key"].startswith("stage:"):
        head = connection.execute(
            "SELECT generation FROM football.resolution_stage_settings WHERE stage=%s",
            (prepared["detail"]["order"],),
        ).fetchone()
        if not head or head[0] != prepared["detail"]["configuration"]["generation"]:
            raise ValueError("stage configuration changed; preview again before approval")
    return prepared


def enqueue_followup(
    connection: Connection[Any], request: dict[str, Any], current: dict[str, Any], recovering: bool
) -> None:
    if recovering or (request["action"] == "VERIFY" and current["detail"]["status"] == "PASS"):
        enqueue_recovery(connection, request["request_id"], current)
    if request["action"] == "RECOVER":
        enqueue_file_recovery(connection, request["request_id"], current["qualification"]["plan"])
    if request["action"] == "RECHECK_PARITY" or (
        request["case_key"].startswith(("resource:", "dataset:"))
        and request["action"] in {"EXCLUDE", "DEFER", "BLOCK", "REQUEST_EVIDENCE", "VERIFY"}
    ):
        enqueue_parity(connection, request["request_id"], request["case_key"])
    if request["case_key"].startswith("stage:"):
        enqueue_stage(connection, request, current)
