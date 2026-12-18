"""Outcomes, metrics, health and persistence of one assessment run.

A run writes only ``provider_integrity_assessments`` and ``provider_integrity_findings``.
Every population record gets one exclusive outcome; outcomes sum to the population
of each scope. Flags overlap and are counted separately. Health per scope follows
the policy's rules in order and records the rule that fired.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import sha256_json
from football.product.provider_integrity.checks import Finding, Record
from football.product.provider_integrity.policies import Policy

METHOD_VERSION = "provider-integrity-method-v1"
NOT_ASSESSED = "NOT_ASSESSED"
OUTCOMES = (
    "CONFIRMED_INVALID",
    "SUSPECTED_INVALID",
    "DISPUTED",
    "DUPLICATE",
    "VERIFIED",
    "UNVERIFIABLE",
    NOT_ASSESSED,
)
OPEN = frozenset({"CONFIRMED", "SUSPECTED", "DISPUTED"})
PROVIDER_SCOPE = "provider"
_WARNING_RULE = "CONFIRMED_ISOLATED_OR_SUSPECTED_SYSTEMATIC_OR_STALE_DISPUTE"
_BATCH = 1000


@dataclass(frozen=True, slots=True)
class Operational:
    """Provider-level operational facts for the DEGRADED rule."""

    failed_parses: int = 0
    latest_acquired_at: datetime | None = None


def outcome(record: Record, findings: Iterable[Finding], policy: Policy) -> str:
    """The record's exclusive outcome, by the policy's precedence."""
    live = [finding for finding in findings if finding.status != "REFUTED"]
    integrity = {finding.status for finding in live if not finding.duplicate}
    if "CONFIRMED" in integrity:
        return "CONFIRMED_INVALID"
    if "SUSPECTED" in integrity:
        return "SUSPECTED_INVALID"
    if "DISPUTED" in integrity:
        return "DISPUTED"
    if any(finding.duplicate for finding in live):
        return "DUPLICATE"
    stored = record.stored_score() or (record.raw.score() if record.raw else None)
    if stored is not None and any(value.score() == stored for value in record.same_event(policy)):
        return "VERIFIED"
    return "UNVERIFIABLE"


def scopes(record: Record) -> tuple[str, str]:
    return PROVIDER_SCOPE, f"competition:{record.scope}"


def fingerprint(record: Record, finding: Finding) -> str:
    """Provider, natural key, field and wrong value (section 3, Recurrence)."""
    day = record.value_day()
    key: list[Any] = (
        [day.isoformat(), str(record.home_team), str(record.away_team)]
        if day is not None and record.home_team is not None and record.away_team is not None
        else [record.native_id]
    )
    return sha256_json([record.provider, key, finding.check, finding.field, finding.stored])


def population_sha256(records: Iterable[Record]) -> str:
    lines = sorted(f"{record.subject_id}\t{record.native_id}\n" for record in records)
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def start(
    connection: Connection[Any],
    *,
    provider: str,
    kind: str,
    policy: Policy,
    actor: str,
    population_definition: dict[str, Any],
    basis: UUID | None = None,
    source_revision: str | None = None,
) -> UUID:
    row = connection.execute(
        """INSERT INTO football.provider_integrity_assessments
               (provider_code, kind, policy_version, method_version, basis_assessment_id,
                source_revision, population_definition, actor)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING assessment_id""",
        (
            provider,
            kind,
            policy.version,
            METHOD_VERSION,
            basis,
            source_revision,
            Jsonb(population_definition),
            actor,
        ),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def fail(connection: Connection[Any], assessment_id: UUID, error: str) -> None:
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'FAILED', error = %s, finished_at = clock_timestamp()
            WHERE assessment_id = %s AND status = 'RUNNING'""",
        (error[:2000] or "failed", assessment_id),
    )


def complete(
    connection: Connection[Any],
    assessment_id: UUID,
    *,
    policy: Policy,
    records: list[Record],
    findings: dict[str, list[Finding]],
    assessed: set[str],
    watermark: datetime,
    operational: Operational,
    source_revision: str | None = None,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write findings and the run's counts, coverage and health; returns the result."""
    outcomes = {
        record.subject_id: outcome(record, findings.get(record.subject_id, ()), policy)
        if record.subject_id in assessed
        else NOT_ASSESSED
        for record in records
    }
    rows = []
    for record in records:
        if record.subject_id not in assessed:
            continue
        for finding in findings.get(record.subject_id, ()):
            rows.append(_row(assessment_id, record, finding, outcomes[record.subject_id], policy))
    with connection.cursor() as cursor:
        for start_at in range(0, len(rows), _BATCH):
            cursor.executemany(_INSERT_FINDING, rows[start_at : start_at + _BATCH])
    outcome_counts, flag_counts, coverage = _metrics(records, findings, outcomes, assessed)
    first_seen = _dispute_first_seen(connection, records[0].provider if records else "", rows)
    systematic = _systematic_counts(records, findings, policy)
    members: dict[str, list[Record]] = defaultdict(list)
    for record in records:
        for scope in scopes(record):
            members[scope].append(record)
    if not coverage:
        coverage = {
            PROVIDER_SCOPE: {
                "acquired": 0,
                "assessed": 0,
                "ratio": 0.0,
                "denominator": "assessed",
            }
        }
        outcome_counts = {PROVIDER_SCOPE: {name: 0 for name in OUTCOMES}}
        flag_counts = {PROVIDER_SCOPE: {}}
        health = {
            PROVIDER_SCOPE: {
                "coverage": coverage[PROVIDER_SCOPE],
                "policy_version": policy.version,
                "outcomes": {},
                "health": "INSUFFICIENT_EVIDENCE",
                "rule": "NO_ASSESSABLE_RECORDS",
            }
        }
    else:
        health = {
            scope: classify(
                members[scope],
                findings,
                outcomes,
                policy,
                coverage[scope],
                watermark,
                operational,
                first_seen,
                systematic,
            )
            for scope in coverage
        }
    # subject, check, status, fingerprint
    finding_digest = sha256_json(sorted([row[2], row[10], row[13], row[16]] for row in rows))
    result = {
        "assessment_id": str(assessment_id),
        "population_count": len(records),
        "population_sha256": population_sha256(records),
        "outcome_counts": outcome_counts,
        "flag_counts": flag_counts,
        "coverage": coverage,
        "health": health,
        "findings": len(rows),
        "summary": summary or {},
    }
    evidence = sha256_json(
        {
            **result,
            "findings_sha256": finding_digest,
            "watermark": watermark.isoformat(),
            "policy_sha256": policy.sha256,
        }
    )
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'COMPLETED', finished_at = clock_timestamp(),
                  knowledge_watermark = %s, population_count = %s, population_sha256 = %s,
                  outcome_counts = %s, flag_counts = %s, coverage = %s, health = %s,
                  summary = %s, evidence_sha256 = %s,
                  source_revision = coalesce(source_revision, %s)
            WHERE assessment_id = %s AND status = 'RUNNING'""",
        (
            watermark,
            len(records),
            result["population_sha256"],
            Jsonb(outcome_counts),
            Jsonb(flag_counts),
            Jsonb(coverage),
            Jsonb(health),
            Jsonb(result["summary"]),
            evidence,
            source_revision,
            assessment_id,
        ),
    )
    result["evidence_sha256"] = evidence
    return result


def classify(
    members: list[Record],
    findings: dict[str, list[Finding]],
    outcomes: dict[str, str],
    policy: Policy,
    coverage: dict[str, Any],
    watermark: datetime,
    operational: Operational,
    first_seen: dict[str, datetime],
    systematic: dict[str, int],
) -> dict[str, Any]:
    """Policy v1 health rules, in order, for one scope; records the rule that fired.

    ``systematic`` counts the records with an open finding under each root cause,
    across the whole run.
    """
    open_items = [
        (record, finding)
        for record in members
        for finding in findings.get(record.subject_id, ())
        if finding.status in OPEN
        and not finding.duplicate
        and outcomes[record.subject_id] != NOT_ASSESSED
    ]

    def systematic_key(record: Record, finding: Finding) -> bool:
        cause = policy.root_cause(finding.check, record.source_path)
        return cause is not None and cause.systematic and systematic.get(cause.key, 0) >= 2

    review = timedelta(days=policy.window_days("dispute_review_days"))
    stale_source = operational.latest_acquired_at is not None and (
        watermark - operational.latest_acquired_at
        > timedelta(days=policy.window_days("source_staleness_days"))
    )
    base = {
        "coverage": coverage,
        "policy_version": policy.version,
        "outcomes": dict(Counter(outcomes[r.subject_id] for r in members)),
    }
    if any(f.status == "CONFIRMED" and systematic_key(r, f) and r.eligible for r, f in open_items):
        return {**base, "health": "CRITICAL", "rule": "CONFIRMED_SYSTEMATIC_ADMITTED"}
    if any(
        (f.status == "CONFIRMED")
        or (f.status == "SUSPECTED" and systematic_key(r, f))
        or (
            f.status == "DISPUTED"
            and watermark - first_seen.get(fingerprint(r, f), watermark) > review
        )
        for r, f in open_items
    ):
        return {**base, "health": "WARNING", "rule": _WARNING_RULE}
    if not open_items and (operational.failed_parses > 0 or stale_source):
        return {
            **base,
            "health": "DEGRADED",
            "rule": "OPERATIONAL_FAILURE",
            "failed_parses": operational.failed_parses,
            "stale_source": stale_source,
        }
    corroborated = all(outcomes[r.subject_id] in {"VERIFIED", "DUPLICATE"} for r in members)
    if members and not open_items and coverage["assessed"] == coverage["acquired"] and corroborated:
        return {**base, "health": "HEALTHY", "rule": "FULL_COVERAGE_ALL_CORROBORATED"}
    return {**base, "health": "INSUFFICIENT_EVIDENCE", "rule": "PARTIAL_COVERAGE_OR_UNCORROBORATED"}


def _systematic_counts(
    records: list[Record], findings: dict[str, list[Finding]], policy: Policy
) -> dict[str, int]:
    keyed: dict[str, set[str]] = defaultdict(set)
    for record in records:
        for finding in findings.get(record.subject_id, ()):
            cause = policy.root_cause(finding.check, record.source_path)
            if cause is not None and finding.status in OPEN:
                keyed[cause.key].add(record.subject_id)
    return {key: len(members) for key, members in keyed.items()}


def _metrics(
    records: list[Record],
    findings: dict[str, list[Finding]],
    outcomes: dict[str, str],
    assessed: set[str],
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]], dict[str, dict[str, Any]]]:
    outcome_counts: dict[str, Counter[str]] = defaultdict(Counter)
    flag_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for record in records:
        flags = {
            flag
            for f in findings.get(record.subject_id, ())
            if f.status != "REFUTED"
            for flag in f.flags
        }
        if record.precision == "DATE_ONLY" or (
            record.raw and record.raw.parsed_precision == "DATE_ONLY"
        ):
            flags.add("DATE_ONLY")
        for scope in scopes(record):
            outcome_counts[scope][outcomes[record.subject_id]] += 1
            if record.subject_id in assessed:
                flag_counts[scope].update(flags)
    coverage: dict[str, dict[str, Any]] = {}
    for scope, counts in outcome_counts.items():
        acquired = sum(counts.values())
        done = acquired - counts[NOT_ASSESSED]
        coverage[scope] = {
            "acquired": acquired,
            "assessed": done,
            "ratio": round(done / acquired, 6) if acquired else 0.0,
            # Exclusive outcomes use the assessed records as their denominator.
            "denominator": "assessed",
        }
    return (
        {
            scope: {name: counts[name] for name in OUTCOMES}
            for scope, counts in outcome_counts.items()
        },
        {scope: dict(sorted(counts.items())) for scope, counts in flag_counts.items()},
        coverage,
    )


def _dispute_first_seen(
    connection: Connection[Any], provider: str, rows: list[tuple[Any, ...]]
) -> dict[str, datetime]:
    disputed = sorted({row[16] for row in rows if row[13] == "DISPUTED"})
    if not disputed:
        return {}
    found = connection.execute(
        """SELECT f.fingerprint, min(f.created_at)
             FROM football.provider_integrity_findings f
             JOIN football.provider_integrity_assessments a USING (assessment_id)
            WHERE a.provider_code = %s AND a.status = 'COMPLETED' AND f.status = 'DISPUTED'
              AND f.fingerprint = ANY(%s)
            GROUP BY f.fingerprint""",
        (provider, disputed),
    ).fetchall()
    return {str(key): value for key, value in found}


_INSERT_FINDING = """
INSERT INTO football.provider_integrity_findings (
    assessment_id, subject_kind, subject_id, fixture_id, provider_native_id,
    source_snapshot_id, source_revision, scope_key, field, stored_value,
    check_code, outcome, flags, status, status_reason, raw_value, fingerprint,
    independent_values, root_cause_layer, root_cause_key, evidence
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def _row(
    assessment_id: UUID, record: Record, finding: Finding, record_outcome: str, policy: Policy
) -> tuple[Any, ...]:
    cause = policy.root_cause(finding.check, record.source_path)
    return (
        assessment_id,
        record.subject_kind,
        record.subject_id,
        record.fixture_id,
        record.native_id,
        record.snapshot_id,
        record.source_revision,
        f"competition:{record.scope}",
        finding.field,
        Jsonb(finding.stored) if finding.stored is not None else None,
        finding.check,
        record_outcome,
        list(finding.flags),
        finding.status,
        finding.reason[:500],
        Jsonb(finding.raw) if finding.raw is not None else None,
        fingerprint(record, finding),
        Jsonb([value.as_json() for value in finding.independent]),
        cause.layer if cause is not None else finding.layer,
        cause.key if cause is not None else None,
        Jsonb({**finding.evidence, "raw_status": record.raw_status}),
    )
