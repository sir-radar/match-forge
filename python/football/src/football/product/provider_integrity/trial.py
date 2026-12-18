"""Stage 22: Evidence-driven provider reinstatement helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.provider_admission import ProviderDecision, record_provider_decision


@dataclass(frozen=True, slots=True)
class ReinstatementReadiness:
    provider_code: str
    open_incidents: int
    latest_clean_trial_id: UUID | None
    control_seq: int
    ready: bool
    blockers: tuple[str, ...]


def check_reinstatement_readiness(connection: Connection[Any], provider_code: str) -> ReinstatementReadiness:
    """Return whether a provider satisfies database preconditions for reinstatement."""
    row = connection.execute(
        """SELECT p.control_seq,
                  (SELECT count(*) FROM football.provider_integrity_incidents i
                   WHERE i.provider_code = p.code AND i.current_state <> 'RESOLVED'),
                  (SELECT a.assessment_id FROM football.provider_integrity_assessments a
                   WHERE a.provider_code = p.code
                     AND a.kind = 'TRIAL'
                     AND a.status = 'COMPLETED'
                     AND NOT EXISTS (
                         SELECT 1 FROM football.provider_integrity_findings f
                         WHERE f.assessment_id = a.assessment_id AND f.status = 'CONFIRMED'
                     )
                   ORDER BY a.finished_at DESC NULLS LAST, a.started_at DESC LIMIT 1)
           FROM football.providers p
           WHERE p.code = %s""",
        (provider_code,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown provider {provider_code}")

    control_seq = int(row[0])
    open_incidents = int(row[1])
    trial_id: UUID | None = row[2]
    blockers: list[str] = []
    if open_incidents > 0:
        blockers.append(f"{open_incidents} unresolved provider integrity incident(s)")
    if trial_id is None:
        blockers.append("no clean completed TRIAL assessment")

    return ReinstatementReadiness(
        provider_code=provider_code,
        open_incidents=open_incidents,
        latest_clean_trial_id=trial_id,
        control_seq=control_seq,
        ready=not blockers,
        blockers=tuple(blockers),
    )


def apply_reinstatement(
    connection: Connection[Any],
    *,
    provider_code: str,
    actor: str,
    reason: str,
    owner_confirmation_id: UUID,
    target_state: str = "CONDITIONAL",
    canonical_level: str = "FULL",
    model_input_level: str = "FULL",
    approved_revision: str | None = None,
) -> dict[str, Any]:
    """Reinstate a provider once readiness preconditions and owner confirmation are present."""
    readiness = check_reinstatement_readiness(connection, provider_code)
    if not readiness.ready or readiness.latest_clean_trial_id is None:
        raise ValueError(f"provider {provider_code} not ready for reinstatement: {', '.join(readiness.blockers)}")

    return record_provider_decision(
        connection,
        ProviderDecision(
            provider_code=provider_code,
            kind="TRUST",
            channel="ALL",
            scope_kind="PROVIDER",
            scope_value="*",
            state=target_state,
            canonical_level=canonical_level,
            model_input_level=model_input_level,
            approved_revision=approved_revision,
            cause="OPERATIONAL",
            origin="OPERATION",
            actor=actor,
            reason=reason,
            evidence={"reinstatement_trial_id": str(readiness.latest_clean_trial_id)},
            expected_control_seq=readiness.control_seq,
            assessment_id=str(readiness.latest_clean_trial_id),
            owner_confirmation_id=str(owner_confirmation_id),
        ),
    )
