"""Incident-linked remediation tracking and governed deletion candidates (PIC Stage 16).

Implements Provider Integrity Center section 5 (docs/architecture/provider-integrity-center.md):
- Appends REMEDIATION_PLANNED, REMEDIATION_STARTED, and REMEDIATION_EXECUTED events/receipts.
- Aggregates remediation metrics strictly from REMEDIATION_EXECUTED receipts (PIC-11).
- Reuses ``football.product.fixture_deletion`` reference checks to classify confirmed-finding
  deletion candidates without duplicating dependency/deletion logic.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product import fixture_deletion
from football.product.provider_integrity.policy import append_incident_event

REMEDIATION_KINDS = (
    "HOLD_OR_RELEASE",
    "CORRECTION",
    "RECOVERY_BACKFILL",
    "CONSOLIDATION",
    "PHYSICAL_DELETION",
    "REBUILD",
    "RECURRENCE_GUARD",
)


@dataclass(frozen=True, slots=True)
class RemediationMetrics:
    """Counts measured strictly from REMEDIATION_EXECUTED receipts."""

    provider_code: str | None
    receipt_count: int
    by_kind: dict[str, int]
    corrected: int
    physically_deleted: int
    recovered: int
    held_or_released: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_code": self.provider_code,
            "receipt_count": self.receipt_count,
            "by_kind": self.by_kind,
            "corrected": self.corrected,
            "physically_deleted": self.physically_deleted,
            "recovered": self.recovered,
            "held_or_released": self.held_or_released,
        }


def record_remediation_plan(
    connection: Connection[Any],
    *,
    incident_id: UUID | str,
    steps: list[dict[str, Any]],
    actor: str,
    reason: str = "Remediation plan recorded",
) -> str:
    """Record a REMEDIATION_PLANNED event on an incident."""
    if not steps:
        raise ValueError("remediation plan needs at least one step")
    return append_incident_event(
        connection,
        incident_id,
        kind="REMEDIATION_PLANNED",
        actor=actor,
        reason=reason,
        evidence={"steps": steps, "step_count": len(steps)},
    )


def start_remediation(
    connection: Connection[Any],
    *,
    incident_id: UUID | str,
    kind: str,
    actor: str,
    manifest_sha256: str | None = None,
    owner_confirmation_id: str | None = None,
    reason: str | None = None,
) -> str:
    """Record REMEDIATION_STARTED and transition an open incident to REMEDIATING."""
    if kind not in REMEDIATION_KINDS:
        raise ValueError(f"unknown remediation kind {kind}")
    row = connection.execute(
        "SELECT current_state FROM football.provider_integrity_incidents WHERE incident_id = %s",
        (incident_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown provider integrity incident {incident_id}")
    state = row[0]
    evidence: dict[str, Any] = {"kind": kind}
    if manifest_sha256:
        evidence["manifest_sha256"] = manifest_sha256
    if owner_confirmation_id:
        evidence["owner_confirmation_id"] = owner_confirmation_id
    event_id = append_incident_event(
        connection,
        incident_id,
        kind="REMEDIATION_STARTED",
        actor=actor,
        reason=reason or f"Started {kind} remediation",
        evidence=evidence,
    )
    if state in ("DETECTED", "INVESTIGATING", "CONTAINED", "REOPENED"):
        append_incident_event(
            connection,
            incident_id,
            kind="REMEDIATING",
            actor=actor,
            reason=f"Incident moved to REMEDIATING for {kind}",
            evidence={"started_event_id": event_id, "kind": kind},
        )
    return event_id


def record_remediation_receipt(
    connection: Connection[Any],
    *,
    incident_id: UUID | str,
    kind: str,
    finding_ids: list[str],
    executor: str,
    commit_sha: str,
    before_counts: dict[str, int],
    after_counts: dict[str, int],
    actor: str,
    details: dict[str, Any] | None = None,
    reason: str | None = None,
) -> str:
    """Append a typed REMEDIATION_EXECUTED receipt with measured before/after counts."""
    if kind not in REMEDIATION_KINDS:
        raise ValueError(f"unknown remediation kind {kind}")
    evidence: dict[str, Any] = {
        "kind": kind,
        "finding_ids": list(finding_ids),
        "executor": executor,
        "commit_sha": commit_sha,
        "before_counts": dict(before_counts),
        "after_counts": dict(after_counts),
    }
    if details:
        evidence["details"] = dict(details)
    return append_incident_event(
        connection,
        incident_id,
        kind="REMEDIATION_EXECUTED",
        actor=actor,
        reason=reason or f"Executed {kind} remediation ({executor})",
        evidence=evidence,
    )


def _receipt_delta(evidence: dict[str, Any]) -> int:
    before = evidence.get("before_counts") or {}
    after = evidence.get("after_counts") or {}
    details = evidence.get("details") or {}
    if isinstance(details.get("affected_rows"), int):
        return int(details["affected_rows"])
    total = 0
    for key, val in before.items():
        if isinstance(val, int) and isinstance(after.get(key), int):
            total += max(0, val - int(after[key]))
    return total


def remediation_metrics(
    connection: Connection[Any],
    *,
    provider_code: str | None = None,
) -> RemediationMetrics:
    """Aggregate remediation metrics strictly from REMEDIATION_EXECUTED receipts (PIC-11)."""
    query = """
        SELECT e.evidence
          FROM football.provider_integrity_incident_events e
          JOIN football.provider_integrity_incidents i ON i.incident_id = e.incident_id
         WHERE e.kind = 'REMEDIATION_EXECUTED'
    """
    params: list[Any] = []
    if provider_code is not None:
        query += " AND i.provider_code = %s"
        params.append(provider_code)

    by_kind: Counter[str] = Counter()
    corrected = deleted = recovered = held = receipt_count = 0
    for (evidence,) in connection.execute(query, params).fetchall():
        receipt_count += 1
        kind = str(evidence.get("kind") or "UNKNOWN")
        by_kind[kind] += 1
        delta = _receipt_delta(evidence)
        if kind == "CORRECTION":
            corrected += delta
        elif kind == "PHYSICAL_DELETION":
            deleted += delta
        elif kind == "RECOVERY_BACKFILL":
            recovered += delta
        elif kind == "HOLD_OR_RELEASE":
            held += delta

    return RemediationMetrics(
        provider_code=provider_code,
        receipt_count=receipt_count,
        by_kind=dict(by_kind),
        corrected=corrected,
        physically_deleted=deleted,
        recovered=recovered,
        held_or_released=held,
    )


def assess_confirmed_deletion_candidates(
    connection: Connection[Any],
    *,
    incident_id: UUID | str,
) -> dict[str, Any]:
    """Classify confirmed-finding fixtures as DELETION_ELIGIBLE or RETAINED_REFERENCED."""
    inc = connection.execute(
        "SELECT provider_code FROM football.provider_integrity_incidents WHERE incident_id = %s",
        (incident_id,),
    ).fetchone()
    if inc is None:
        raise ValueError(f"unknown provider integrity incident {incident_id}")
    provider_code = inc[0]

    rows = connection.execute(
        """SELECT DISTINCT f.fixture_id
             FROM football.provider_integrity_findings f
             JOIN football.provider_integrity_assessments a
               ON a.assessment_id = f.assessment_id
            WHERE a.provider_code = %s
              AND a.kind = 'VERIFICATION'
              AND a.status = 'COMPLETED'
              AND f.status = 'CONFIRMED'
              AND f.fixture_id IS NOT NULL""",
        (provider_code,),
    ).fetchall()
    fixture_ids = [row[0] for row in rows]
    if not fixture_ids:
        return {"incident_id": str(incident_id), "eligible": [], "retained": []}

    retained_map: dict[UUID, list[str]] = {fid: [] for fid in fixture_ids}
    for table, column, append_only in fixture_deletion._references(connection):
        cls = fixture_deletion._retention_class(table, append_only)
        for fid in fixture_deletion._referenced(connection, table, column, fixture_ids):
            retained_map[fid].append(f"{table}.{column}:{cls}")

    eligible = [str(fid) for fid in fixture_ids if not retained_map[fid]]
    retained = [
        {"fixture_id": str(fid), "reasons": reasons}
        for fid, reasons in retained_map.items()
        if reasons
    ]
    return {"incident_id": str(incident_id), "eligible": eligible, "retained": retained}
