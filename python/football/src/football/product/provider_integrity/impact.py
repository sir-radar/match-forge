"""Downstream impact assessment for provider integrity failures (PIC Stage 15).

Implements Provider Integrity Center section 6 (docs/architecture/provider-integrity-center.md):
evaluates downstream exposure (forecasts, standings, settlements, statistics) for affected
fixtures without implicating unaffected objects whose cutoff precedes eligibility.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import sha256_json
from football.product.provider_integrity.engine import METHOD_VERSION


@dataclass(frozen=True, slots=True)
class ImpactFinding:
    """One downstream subject evaluated in an IMPACT assessment."""

    subject_kind: str
    subject_id: str
    fixture_id: UUID | None
    scope_key: str
    impact_status: str
    reason: str
    evidence: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ImpactAssessmentResult:
    """Summary of one IMPACT assessment run."""

    assessment_id: str
    provider_code: str
    incident_id: str | None
    status_counts: dict[str, int]
    subject_counts: dict[str, int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "assessment_id": self.assessment_id,
            "provider_code": self.provider_code,
            "incident_id": self.incident_id,
            "status_counts": self.status_counts,
            "subject_counts": self.subject_counts,
        }


def _fixture_eligibility_windows(
    connection: Connection[Any], fixture_ids: list[UUID]
) -> dict[UUID, tuple[UUID, UUID, UUID, datetime, datetime | None]]:
    rows = connection.execute(
        """SELECT f.fixture_id, f.competition_id, f.home_team_id, f.away_team_id, f.kickoff_at,
                  min(d.decided_at) FILTER (WHERE d.eligible)
             FROM football.product_fixtures f
             LEFT JOIN football.product_match_history_decisions d
               ON d.fixture_id = f.fixture_id
            WHERE f.fixture_id = ANY(%s::uuid[])
            GROUP BY f.fixture_id, f.competition_id, f.home_team_id,
                     f.away_team_id, f.kickoff_at""",
        (fixture_ids,),
    ).fetchall()
    return {row[0]: (row[1], row[2], row[3], row[4], row[5]) for row in rows}


def _forecast_impacts(
    connection: Connection[Any],
    fixture_id: UUID,
    comp_id: UUID,
    home_id: UUID,
    away_id: UUID,
    kickoff_at: datetime,
    earliest_eligible: datetime | None,
) -> list[ImpactFinding]:
    rows = connection.execute(
        """SELECT pf.forecast_id::text, pf.knowledge_cutoff, pf.football_cutoff,
                  pf.model_artifact_sha256
             FROM football.product_forecasts pf
             JOIN football.product_fixtures tf ON tf.fixture_id = pf.fixture_id
            WHERE (tf.home_team_id IN (%s, %s) OR tf.away_team_id IN (%s, %s))
              AND pf.football_cutoff > %s""",
        (home_id, away_id, home_id, away_id, kickoff_at),
    ).fetchall()
    findings: list[ImpactFinding] = []
    for forecast_id, knowledge_cutoff, football_cutoff, artifact_sha in rows:
        if earliest_eligible is None or knowledge_cutoff < earliest_eligible:
            status = "NOT_AFFECTED"
            reason = "forecast knowledge_cutoff precedes fixture eligibility"
        else:
            status = "EXPOSED"
            reason = "fixture was eligible before forecast knowledge_cutoff and kickoff"
        findings.append(
            ImpactFinding(
                subject_kind="FORECAST",
                subject_id=forecast_id,
                fixture_id=fixture_id,
                scope_key=f"competition:{comp_id}",
                impact_status=status,
                reason=reason,
                evidence={
                    "knowledge_cutoff": knowledge_cutoff.isoformat(),
                    "football_cutoff": football_cutoff.isoformat(),
                    "earliest_eligible": earliest_eligible.isoformat()
                    if earliest_eligible
                    else None,
                    "artifact_sha256": artifact_sha,
                },
            )
        )
    return findings


def _standings_and_settlement_impacts(
    connection: Connection[Any],
    fixture_id: UUID,
    comp_id: UUID,
    home_id: UUID,
    away_id: UUID,
    provider_code: str,
) -> list[ImpactFinding]:
    findings: list[ImpactFinding] = []
    standings = connection.execute(
        """SELECT team_id::text, source_provider_code
             FROM football.product_standings
            WHERE competition_id = %s AND team_id IN (%s, %s)""",
        (comp_id, home_id, away_id),
    ).fetchall()
    for team_id, src in standings:
        status = "EXPOSED" if src == provider_code else "NOT_AFFECTED"
        findings.append(
            ImpactFinding(
                subject_kind="STANDINGS",
                subject_id=f"{comp_id}:{team_id}",
                fixture_id=fixture_id,
                scope_key=f"competition:{comp_id}",
                impact_status=status,
                reason=(
                    "standings row sourced from affected provider"
                    if status == "EXPOSED"
                    else f"standings row sourced from {src}"
                ),
                evidence={"source_provider_code": src},
            )
        )

    settlements = connection.execute(
        """SELECT r.prediction_id::text, r.settled_at
             FROM football.external_prediction_results r
             JOIN football.external_predictions p ON p.prediction_id = r.prediction_id
            WHERE p.fixture_id = %s""",
        (fixture_id,),
    ).fetchall()
    for pred_id, settled_at in settlements:
        findings.append(
            ImpactFinding(
                subject_kind="SETTLEMENT",
                subject_id=pred_id,
                fixture_id=fixture_id,
                scope_key=f"competition:{comp_id}",
                impact_status="EXPOSED",
                reason="external prediction settled against affected fixture",
                evidence={"settled_at": settled_at.isoformat()},
            )
        )

    stats = connection.execute(
        """SELECT decision_id::text, metric
             FROM football.fixture_statistic_decisions
            WHERE fixture_id = %s""",
        (fixture_id,),
    ).fetchall()
    for dec_id, metric in stats:
        findings.append(
            ImpactFinding(
                subject_kind="STATISTIC",
                subject_id=dec_id,
                fixture_id=fixture_id,
                scope_key=f"competition:{comp_id}",
                impact_status="EXPOSED",
                reason=f"statistic decision for {metric} references affected fixture",
                evidence={"metric": metric},
            )
        )
    return findings


def _persist_impact_findings(
    connection: Connection[Any],
    *,
    assessment_id: UUID,
    provider_code: str,
    incident_id: UUID | str | None,
    items: list[ImpactFinding],
) -> None:
    rows = []
    for item in items:
        outcome = "VERIFIED" if item.impact_status == "NOT_AFFECTED" else "SUSPECTED_INVALID"
        status = "REFUTED" if item.impact_status == "NOT_AFFECTED" else "SUSPECTED"
        fp = sha256_json([provider_code, item.subject_kind, item.subject_id, str(item.fixture_id)])
        rows.append(
            (
                assessment_id,
                item.subject_kind,
                item.subject_id,
                item.fixture_id,
                item.subject_id,
                item.scope_key,
                "DOWNSTREAM_IMPACT",
                outcome,
                ["SCORE"],
                status,
                item.reason,
                fp,
                Jsonb(item.evidence),
                item.impact_status,
                incident_id,
            )
        )
    if rows:
        with connection.cursor() as cur:
            cur.executemany(
                """INSERT INTO football.provider_integrity_findings
                       (assessment_id, subject_kind, subject_id, fixture_id,
                        provider_native_id, scope_key, check_code, outcome, flags,
                        status, status_reason, fingerprint, evidence,
                        impact_status, incident_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                rows,
            )


def assess_impact(
    connection: Connection[Any],
    *,
    provider_code: str,
    fixture_ids: list[UUID],
    incident_id: UUID | str | None = None,
    policy_version: int = 1,
    actor: str = "policy:v1",
) -> ImpactAssessmentResult:
    """Run an IMPACT assessment across downstream objects for the given fixtures."""
    row = connection.execute(
        """INSERT INTO football.provider_integrity_assessments
               (provider_code, kind, policy_version, method_version,
                population_definition, actor)
           VALUES (%s, 'IMPACT', %s, %s, %s, %s)
           RETURNING assessment_id""",
        (
            provider_code,
            policy_version,
            METHOD_VERSION,
            Jsonb({"fixture_ids": [str(fid) for fid in fixture_ids]}),
            actor,
        ),
    ).fetchone()
    assert row is not None
    assessment_id = UUID(str(row[0]))

    windows = _fixture_eligibility_windows(connection, fixture_ids)
    items: list[ImpactFinding] = []
    for fid, (comp_id, home_id, away_id, kickoff_at, earliest_eligible) in windows.items():
        items.extend(
            _forecast_impacts(
                connection, fid, comp_id, home_id, away_id, kickoff_at, earliest_eligible
            )
        )
        items.extend(
            _standings_and_settlement_impacts(
                connection, fid, comp_id, home_id, away_id, provider_code
            )
        )

    _persist_impact_findings(
        connection,
        assessment_id=assessment_id,
        provider_code=provider_code,
        incident_id=incident_id,
        items=items,
    )

    status_counts = dict(Counter(item.impact_status for item in items))
    subject_counts = dict(Counter(item.subject_kind for item in items))
    pop_sha = sha256_json(sorted(f"{i.subject_kind}:{i.subject_id}" for i in items))
    ev_sha = sha256_json({"status_counts": status_counts, "subject_counts": subject_counts})
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'COMPLETED', finished_at = clock_timestamp(),
                  knowledge_watermark = clock_timestamp(),
                  population_count = %s, population_sha256 = %s,
                  summary = %s, evidence_sha256 = %s
            WHERE assessment_id = %s""",
        (
            len(items),
            pop_sha,
            Jsonb(
                {
                    "incident_id": str(incident_id) if incident_id else None,
                    "status_counts": status_counts,
                    "subject_counts": subject_counts,
                }
            ),
            ev_sha,
            assessment_id,
        ),
    )
    return ImpactAssessmentResult(
        assessment_id=str(assessment_id),
        provider_code=provider_code,
        incident_id=str(incident_id) if incident_id else None,
        status_counts=status_counts,
        subject_counts=subject_counts,
    )
