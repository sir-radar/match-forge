"""Permanent recurrence prevention for remediated provider corruption (PIC Stage 14).

Registers active recurrence fingerprints from CONFIRMED findings and checks completed
FULL assessments against active fingerprints, reopening/escalating incidents and
applying AUTOMATED SUSPENDED decisions on recurrence.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.provider_admission import (
    ProviderDecision,
    ProviderDecisionError,
    record_provider_decision,
)
from football.product.provider_integrity.policy import append_incident_event

RECURRENCE_SQLSTATE = "MFP12"


@dataclass(frozen=True, slots=True)
class RecurrenceCheckResult:
    """Summary of a FULL-assessment recurrence check."""

    assessment_id: str
    provider_code: str
    matched_fingerprints: int
    incidents_reopened_or_notified: int
    suspensions_recorded: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "assessment_id": self.assessment_id,
            "provider_code": self.provider_code,
            "matched_fingerprints": self.matched_fingerprints,
            "incidents_reopened_or_notified": self.incidents_reopened_or_notified,
            "suspensions_recorded": self.suspensions_recorded,
        }


def _natural_key_for_finding(
    connection: Connection[Any], fixture_id: UUID | str | None, native_id: str
) -> dict[str, str]:
    if fixture_id is not None:
        row = connection.execute(
            """SELECT to_char(kickoff_at AT TIME ZONE 'UTC', 'YYYY-MM-DD'),
                      home_team_id::text, away_team_id::text
                 FROM football.product_fixtures
                WHERE fixture_id = %s""",
            (fixture_id,),
        ).fetchone()
        if row is not None and row[0] and row[1] and row[2]:
            return {"day": row[0], "home_team_id": row[1], "away_team_id": row[2]}
    return {"native_id": native_id}


def register_fingerprints(
    connection: Connection[Any],
    *,
    incident_id: UUID | str,
    finding_ids: list[UUID | str] | None = None,
) -> int:
    """Register active recurrence fingerprints from CONFIRMED findings for an incident."""
    inc = connection.execute(
        """SELECT provider_code, root_cause_key
             FROM football.provider_integrity_incidents
            WHERE incident_id = %s""",
        (incident_id,),
    ).fetchone()
    if inc is None:
        raise ValueError(f"unknown provider integrity incident {incident_id}")
    provider_code, root_cause_key = inc

    params: list[Any] = [provider_code, root_cause_key]
    where_extra = ""
    if finding_ids:
        where_extra = " AND f.finding_id = ANY(%s::uuid[])"
        params.append([str(fid) for fid in finding_ids])

    rows = connection.execute(
        f"""SELECT f.finding_id, f.fixture_id, f.provider_native_id,
                   f.field, f.stored_value, f.fingerprint,
                   coalesce(f.root_cause_key, %s)
              FROM football.provider_integrity_findings f
              JOIN football.provider_integrity_assessments a
                ON a.assessment_id = f.assessment_id
             WHERE a.provider_code = %s
               AND f.status = 'CONFIRMED'{where_extra}""",
        [root_cause_key, provider_code, *params[2:]],
    ).fetchall()

    inserted = 0
    for finding_id, fixture_id, native_id, field, stored_value, fp, rk in rows:
        natural_key = _natural_key_for_finding(connection, fixture_id, native_id)
        res = connection.execute(
            """INSERT INTO football.provider_integrity_recurrence_fingerprints
                   (provider_code, fingerprint, incident_id, finding_id,
                    root_cause_key, field, blocked_value, natural_key)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (provider_code, fingerprint) WHERE active DO NOTHING
               RETURNING fingerprint_id""",
            (
                provider_code,
                fp,
                incident_id,
                finding_id,
                rk,
                field,
                Jsonb(stored_value) if stored_value is not None else None,
                Jsonb(natural_key),
            ),
        ).fetchone()
        if res is not None:
            inserted += 1
    return inserted


def _suspend_for_recurrence(
    connection: Connection[Any],
    *,
    provider_code: str,
    policy_version: int,
    incident_id: str,
    scope_kind: str,
    scope_value: str,
    assessment_id: UUID | str,
    matched_fps: list[str],
    actor: str,
) -> int:
    seq_row = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code = %s FOR SHARE",
        (provider_code,),
    ).fetchone()
    assert seq_row is not None
    decision = ProviderDecision(
        provider_code=provider_code,
        kind="TRUST",
        state="SUSPENDED",
        cause="INTEGRITY",
        origin="AUTOMATED",
        actor=actor,
        reason=f"Recurrence of remediated fingerprint(s) detected in assessment {assessment_id}",
        evidence={
            "assessment_id": str(assessment_id),
            "matched_fingerprints": matched_fps[:50],
        },
        expected_control_seq=int(seq_row[0]),
        scope_kind=scope_kind,
        scope_value=scope_value,
        canonical_level="NONE",
        model_input_level="CONFIRMED_ONLY",
        policy_version=str(policy_version),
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
        actor=actor,
        reason=f"Linked recurrence suspension {recorded.decision_id}",
        evidence={"decision_id": recorded.decision_id, "control_seq": recorded.control_seq},
        decision_id=recorded.decision_id,
        assessment_id=assessment_id,
    )
    append_incident_event(
        connection,
        incident_id,
        kind="AUTO_RESTRICTED",
        actor=actor,
        reason=f"Suspended {scope_kind}:{scope_value} on recurrence",
        evidence={"decision_id": recorded.decision_id, "matched": len(matched_fps)},
        decision_id=recorded.decision_id,
        assessment_id=assessment_id,
    )
    return 1


def check_assessment_recurrence(
    connection: Connection[Any],
    assessment_id: UUID | str,
    *,
    actor: str | None = None,
) -> RecurrenceCheckResult:
    """Check a completed assessment's findings against active recurrence fingerprints."""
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
    matches = connection.execute(
        """SELECT r.incident_id::text, i.scope_kind, i.scope_value,
                  array_agg(DISTINCT r.fingerprint::text)
             FROM football.provider_integrity_findings f
             JOIN football.provider_integrity_recurrence_fingerprints r
               ON r.provider_code = %s AND r.active AND r.fingerprint = f.fingerprint
             JOIN football.provider_integrity_incidents i
               ON i.incident_id = r.incident_id
            WHERE f.assessment_id = %s
            GROUP BY r.incident_id, i.scope_kind, i.scope_value""",
        (provider_code, assessment_id),
    ).fetchall()

    matched_total = 0
    notified = 0
    suspensions = 0
    for incident_id, scope_kind, scope_value, fps in matches:
        fp_list = list(fps)
        matched_total += len(fp_list)
        append_incident_event(
            connection,
            incident_id,
            kind="RECURRENCE_DETECTED",
            actor=policy_actor,
            reason=f"Assessment {assessment_id} matched {len(fp_list)} remediated fingerprint(s)",
            evidence={"matched_fingerprints": fp_list[:50], "count": len(fp_list)},
            assessment_id=assessment_id,
        )
        notified += 1
        suspensions += _suspend_for_recurrence(
            connection,
            provider_code=provider_code,
            policy_version=int(policy_version),
            incident_id=incident_id,
            scope_kind=scope_kind,
            scope_value=scope_value,
            assessment_id=assessment_id,
            matched_fps=fp_list,
            actor=policy_actor,
        )

    return RecurrenceCheckResult(
        assessment_id=str(assessment_id),
        provider_code=provider_code,
        matched_fingerprints=matched_total,
        incidents_reopened_or_notified=notified,
        suspensions_recorded=suspensions,
    )
