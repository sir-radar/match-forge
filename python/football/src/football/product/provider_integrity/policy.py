"""Policy evaluator for automatic incident detection, holds, restrictions, and escalation.

Implements Provider Integrity Center section 4 (docs/architecture/provider-integrity-center.md).
Reads completed assessment findings, deduplicates open incidents, applies narrowest-scope
restrictions and PROVIDER_INTEGRITY_HOLD quarantines, and escalates overdue incidents.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import sha256_json
from football.product.provider_admission import (
    LEVEL_RANK,
    ProviderDecision,
    ProviderDecisionError,
    provider_permission,
    record_provider_decision,
)

_SEVERITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
_RESULT_FLAGS = frozenset({"SCORE", "STATUS"})
_SCHEDULE_FLAGS = frozenset({"DATE", "KICKOFF", "DATE_ONLY", "OUT_OF_SEASON", "SEASON_ASSIGNMENT"})
_IDENTITY_FLAGS = frozenset({"IDENTITY_MISMATCH", "PROVIDER_ID_UNSTABLE"})
_SHARED_CODE_LAYERS = frozenset({"PARSER", "NORMALIZATION", "IDENTITY"})

FindingItem = tuple[str, str | None, str, str, list[str], str | None]


@dataclass(frozen=True, slots=True)
class PolicyEvaluationResult:
    """Summary of one policy evaluation pass."""

    assessment_id: str
    provider_code: str
    incidents_opened: int
    incidents_updated: int
    quarantines_added: int
    restrictions_recorded: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "assessment_id": self.assessment_id,
            "provider_code": self.provider_code,
            "incidents_opened": self.incidents_opened,
            "incidents_updated": self.incidents_updated,
            "quarantines_added": self.quarantines_added,
            "restrictions_recorded": self.restrictions_recorded,
        }


def append_incident_event(
    connection: Connection[Any],
    incident_id: UUID | str,
    *,
    kind: str,
    actor: str,
    reason: str,
    evidence: dict[str, Any] | None = None,
    decision_id: UUID | str | None = None,
    assessment_id: UUID | str | None = None,
) -> str:
    """Append one event to an incident's serialized event chain."""
    row = connection.execute(
        """SELECT e.event_id
             FROM football.provider_integrity_incidents i
             LEFT JOIN LATERAL (
                 SELECT event_id FROM football.provider_integrity_incident_events
                  WHERE incident_id = i.incident_id
                  ORDER BY created_at DESC, event_id DESC
                  LIMIT 1
             ) e ON true
            WHERE i.incident_id = %s
            FOR UPDATE OF i""",
        (incident_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown provider integrity incident {incident_id}")
    prev_id = row[0]
    payload = evidence or {}
    digest = sha256_json(payload)
    inserted = connection.execute(
        """INSERT INTO football.provider_integrity_incident_events
               (incident_id, previous_event_id, kind, actor, reason,
                evidence, evidence_sha256, decision_id, assessment_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING event_id::text""",
        (
            incident_id,
            prev_id,
            kind,
            actor,
            reason[:2000],
            Jsonb(payload),
            digest,
            decision_id,
            assessment_id,
        ),
    ).fetchone()
    assert inserted is not None
    return str(inserted[0])


def _scope_for_group(scope_keys: set[str], layer: str | None) -> tuple[str, str]:
    if layer in _SHARED_CODE_LAYERS or len(scope_keys) != 1:
        return "PROVIDER", "*"
    only = next(iter(scope_keys))
    if only.startswith("competition:"):
        comp_id = only.split(":", 1)[1]
        if comp_id and comp_id != "None":
            return "COMPETITION", comp_id
    return "PROVIDER", "*"


def _data_types_for_flags(flags: set[str]) -> tuple[str, ...]:
    types: list[str] = []
    if flags & _RESULT_FLAGS:
        types.append("RESULT")
    if flags & _SCHEDULE_FLAGS:
        types.append("SCHEDULE")
    if flags & _IDENTITY_FLAGS:
        types.append("IDENTITY")
    return tuple(types) or ("RESULT",)


def _severity_for_group(statuses: set[str], flags: set[str], finding_count: int) -> str:
    if "RECURRENCE" in flags or ("CONFIRMED" in statuses and finding_count >= 2):
        return "CRITICAL"
    if "CONFIRMED" in statuses:
        return "HIGH"
    if "SUSPECTED" in statuses and finding_count >= 2:
        return "MEDIUM"
    return "LOW"


def _ensure_incident(
    connection: Connection[Any],
    *,
    provider_code: str,
    root_cause_key: str,
    scope_kind: str,
    scope_value: str,
    severity: str,
    policy_version: int,
    policy_actor: str,
    assessment_id: UUID | str,
    finding_ids: list[str],
) -> tuple[str, str, bool]:
    existing = connection.execute(
        """SELECT incident_id::text, severity, current_state
             FROM football.provider_integrity_incidents
            WHERE provider_code = %s AND root_cause_key = %s
              AND scope_kind = %s AND scope_value = %s
              AND current_state <> 'RESOLVED'
            FOR UPDATE""",
        (provider_code, root_cause_key, scope_kind, scope_value),
    ).fetchone()
    if existing is None:
        dedup_key = f"{provider_code}:{root_cause_key}:{scope_kind}:{scope_value}"
        created = connection.execute(
            """INSERT INTO football.provider_integrity_incidents
                   (provider_code, root_cause_key, scope_kind, scope_value,
                    dedup_key, severity, policy_version)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               RETURNING incident_id::text""",
            (
                provider_code,
                root_cause_key,
                scope_kind,
                scope_value,
                dedup_key,
                severity,
                policy_version,
            ),
        ).fetchone()
        assert created is not None
        incident_id = str(created[0])
        append_incident_event(
            connection,
            incident_id,
            kind="DETECTED",
            actor=policy_actor,
            reason=f"Policy v{policy_version} detected {len(finding_ids)} finding(s)",
            evidence={"finding_ids": finding_ids[:50], "count": len(finding_ids)},
            assessment_id=assessment_id,
        )
        return incident_id, "DETECTED", True

    incident_id, existing_severity, current_state = existing
    append_incident_event(
        connection,
        incident_id,
        kind="FINDINGS_ADDED",
        actor=policy_actor,
        reason=f"Assessment {assessment_id} added {len(finding_ids)} finding(s)",
        evidence={"finding_ids": finding_ids[:50], "count": len(finding_ids)},
        assessment_id=assessment_id,
    )
    if _SEVERITY_RANK[severity] > _SEVERITY_RANK[existing_severity]:
        append_incident_event(
            connection,
            incident_id,
            kind="SEVERITY_RAISED",
            actor=policy_actor,
            reason=f"Severity raised from {existing_severity} to {severity}",
            evidence={"previous_severity": existing_severity, "new_severity": severity},
            assessment_id=assessment_id,
        )
    return str(incident_id), str(current_state), False


def _quarantine_confirmed(
    connection: Connection[Any],
    *,
    provider_code: str,
    root_cause_key: str,
    assessment_id: UUID | str,
    incident_id: str,
    confirmed_fixtures: list[str],
) -> int:
    added = 0
    for fixture_id in confirmed_fixtures:
        res = connection.execute(
            """INSERT INTO football.product_result_quarantines
                   (fixture_id, reason, incident_id, evidence)
               VALUES (%s, 'PROVIDER_INTEGRITY_HOLD', %s, %s)
               ON CONFLICT (fixture_id, reason) WHERE released_at IS NULL DO NOTHING
               RETURNING quarantine_id""",
            (
                fixture_id,
                incident_id,
                Jsonb(
                    {
                        "provider_code": provider_code,
                        "root_cause_key": root_cause_key,
                        "assessment_id": str(assessment_id),
                    }
                ),
            ),
        ).fetchone()
        if res is not None:
            added += 1
    return added


def _apply_auto_restriction(
    connection: Connection[Any],
    *,
    provider_code: str,
    root_cause_key: str,
    scope_kind: str,
    scope_value: str,
    data_types: tuple[str, ...],
    policy_version: int,
    policy_actor: str,
    assessment_id: UUID | str,
    incident_id: str,
    finding_count: int,
) -> int:
    scope_arg: dict[str, Any] = {"data_types": list(data_types)}
    if scope_kind == "COMPETITION":
        scope_arg["competition_id"] = scope_value
    current_perm = provider_permission(connection, provider_code, "CANONICAL", scope=scope_arg)
    if LEVEL_RANK.get(current_perm.level, 0) <= LEVEL_RANK["CONFIRMED_ONLY"]:
        return 0
    seq_row = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code = %s FOR SHARE",
        (provider_code,),
    ).fetchone()
    assert seq_row is not None
    decision = ProviderDecision(
        provider_code=provider_code,
        kind="TRUST",
        state="RESTRICTED",
        cause="INTEGRITY",
        origin="AUTOMATED",
        actor=policy_actor,
        reason=f"Automatic restriction for {root_cause_key} under policy v{policy_version}",
        evidence={
            "root_cause_key": root_cause_key,
            "assessment_id": str(assessment_id),
            "finding_count": finding_count,
            "data_types": list(data_types),
        },
        expected_control_seq=int(seq_row[0]),
        scope_kind=scope_kind,
        scope_value=scope_value,
        canonical_level="CONFIRMED_ONLY",
        model_input_level="CONFIRMED_ONLY",
        policy_version=int(policy_version),
        incident_id=incident_id,
    )
    try:
        recorded = record_provider_decision(connection, decision)
    except ProviderDecisionError:
        return 0
    append_incident_event(
        connection,
        incident_id,
        kind="HOLD_LINKED",
        actor=policy_actor,
        reason=f"Linked integrity decision {recorded.decision_id}",
        evidence={"decision_id": recorded.decision_id, "control_seq": recorded.control_seq},
        decision_id=recorded.decision_id,
        assessment_id=assessment_id,
    )
    append_incident_event(
        connection,
        incident_id,
        kind="AUTO_RESTRICTED",
        actor=policy_actor,
        reason=f"Restricted {scope_kind}:{scope_value} to CONFIRMED_ONLY for {root_cause_key}",
        evidence={"decision_id": recorded.decision_id, "data_types": list(data_types)},
        decision_id=recorded.decision_id,
        assessment_id=assessment_id,
    )
    return 1


def evaluate_assessment(
    connection: Connection[Any],
    assessment_id: UUID | str,
    *,
    actor: str | None = None,
) -> PolicyEvaluationResult:
    """Evaluate a completed assessment's findings under Policy v1."""
    assessment = connection.execute(
        """SELECT provider_code, policy_version, status
             FROM football.provider_integrity_assessments
            WHERE assessment_id = %s""",
        (assessment_id,),
    ).fetchone()
    if assessment is None:
        raise ValueError(f"unknown provider integrity assessment {assessment_id}")
    provider_code, policy_version, status = assessment
    if status != "COMPLETED":
        raise ValueError(f"assessment {assessment_id} is {status}, expected COMPLETED")

    policy_actor = actor or f"policy:v{policy_version}"
    rows = connection.execute(
        """SELECT finding_id::text, fixture_id::text, scope_key, status, flags,
                  root_cause_layer, coalesce(root_cause_key, check_code)
             FROM football.provider_integrity_findings
            WHERE assessment_id = %s AND status IN ('CONFIRMED', 'SUSPECTED')""",
        (assessment_id,),
    ).fetchall()

    grouped: dict[str, list[FindingItem]] = defaultdict(list)
    for finding_id, fixture_id, scope_key, f_status, flags, layer, root_key in rows:
        grouped[root_key].append((finding_id, fixture_id, scope_key, f_status, list(flags), layer))

    opened = updated = quarantines = restrictions = 0
    for root_cause_key, items in sorted(grouped.items()):
        layers = {item[5] for item in items if item[5]}
        layer = next(iter(layers)) if len(layers) == 1 else None
        scope_kind, scope_value = _scope_for_group({item[2] for item in items}, layer)
        statuses = {item[3] for item in items}
        all_flags = {flag for item in items for flag in item[4]}
        incident_id, current_state, is_new = _ensure_incident(
            connection,
            provider_code=provider_code,
            root_cause_key=root_cause_key,
            scope_kind=scope_kind,
            scope_value=scope_value,
            severity=_severity_for_group(statuses, all_flags, len(items)),
            policy_version=int(policy_version),
            policy_actor=policy_actor,
            assessment_id=assessment_id,
            finding_ids=[item[0] for item in items],
        )
        opened += int(is_new)
        updated += int(not is_new)
        if "CONFIRMED" not in statuses:
            continue
        confirmed_fixtures = sorted(
            {item[1] for item in items if item[3] == "CONFIRMED" and item[1]}
        )
        quarantines += _quarantine_confirmed(
            connection,
            provider_code=provider_code,
            root_cause_key=root_cause_key,
            assessment_id=assessment_id,
            incident_id=incident_id,
            confirmed_fixtures=confirmed_fixtures,
        )
        restrictions += _apply_auto_restriction(
            connection,
            provider_code=provider_code,
            root_cause_key=root_cause_key,
            scope_kind=scope_kind,
            scope_value=scope_value,
            data_types=_data_types_for_flags(all_flags),
            policy_version=int(policy_version),
            policy_actor=policy_actor,
            assessment_id=assessment_id,
            incident_id=incident_id,
            finding_count=len(items),
        )
        if current_state in ("DETECTED", "INVESTIGATING", "REOPENED"):
            append_incident_event(
                connection,
                incident_id,
                kind="CONTAINED",
                actor=policy_actor,
                reason=f"Confirmed findings contained for {root_cause_key}",
                evidence={"quarantines_added": len(confirmed_fixtures)},
                assessment_id=assessment_id,
            )

    return PolicyEvaluationResult(
        assessment_id=str(assessment_id),
        provider_code=provider_code,
        incidents_opened=opened,
        incidents_updated=updated,
        quarantines_added=quarantines,
        restrictions_recorded=restrictions,
    )


def escalate_overdue_incidents(
    connection: Connection[Any],
    *,
    critical_ack_hours: int = 24,
    stage_hours: int = 168,
    actor: str = "policy:v1",
    now: datetime | None = None,
) -> list[str]:
    """Escalate unacknowledged CRITICAL incidents or open incidents past their stage window."""
    ref_expr = "%s::timestamptz" if now is not None else "clock_timestamp()"
    params: list[Any] = []
    if now is not None:
        params.extend([now, now])
    params.extend([critical_ack_hours, stage_hours])
    rows = connection.execute(
        f"""SELECT i.incident_id::text, i.severity, i.acknowledged_at, i.current_state
              FROM football.provider_integrity_incidents i
             WHERE i.current_state <> 'RESOLVED'
               AND NOT EXISTS (
                   SELECT 1 FROM football.provider_integrity_incident_events e
                    WHERE e.incident_id = i.incident_id
                      AND e.kind = 'ESCALATED'
                      AND e.created_at >= i.updated_at
               )
               AND (
                   (i.severity = 'CRITICAL' AND i.acknowledged_at IS NULL
                    AND i.opened_at <= ({ref_expr}) - make_interval(hours => %s))
                   OR i.updated_at <= ({ref_expr}) - make_interval(hours => %s)
               )
             ORDER BY i.opened_at""",
        params,
    ).fetchall()
    escalated: list[str] = []
    for incident_id, severity, ack_at, state in rows:
        reason = (
            f"CRITICAL incident unacknowledged past {critical_ack_hours}h"
            if severity == "CRITICAL" and ack_at is None
            else f"Incident in state {state} exceeded {stage_hours}h stage window"
        )
        append_incident_event(
            connection,
            incident_id,
            kind="ESCALATED",
            actor=actor,
            reason=reason,
            evidence={"severity": severity, "state": state, "acknowledged": ack_at is not None},
        )
        escalated.append(str(incident_id))
    return escalated
