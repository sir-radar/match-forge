"""Stage 23: Provider-independent integrity assessment dispatcher across all registered providers.

Reuses dedicated adapters (``openfootball`` and ``soccervital``) without duplicating them,
and assesses every other registered provider in ``football.providers`` using the shared
``engine`` / ``checks`` / ``policies`` pipeline against ``product_provider_fixture_observations``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg import Connection

from football.product.provider_integrity import engine, openfootball as of_assessment, soccervital
from football.product.provider_integrity.checks import DATABASE, FULL, Finding, IndependentValue, Record
from football.product.provider_integrity.policies import Policy

SPECIALIZED_ADAPTERS = ("openfootball", "soccervital")


def list_registered_providers(connection: Connection[Any]) -> list[str]:
    """Return every provider code registered in ``football.providers`` in deterministic order."""
    rows = connection.execute("SELECT code FROM football.providers ORDER BY code").fetchall()
    return [str(row[0]) for row in rows]


def _load_generic_records(connection: Connection[Any], provider_code: str) -> list[Record]:
    rows = connection.execute(
        """SELECT DISTINCT ON (provider_match_id)
                  provider_match_id, canonical_fixture_id, kickoff_at,
                  home_score, away_score, canonical_status
             FROM football.product_provider_fixture_observations
            WHERE provider_code = %s
            ORDER BY provider_match_id, observed_at DESC, observation_id DESC""",
        (provider_code,),
    ).fetchall()
    records: list[Record] = []
    for row in rows:
        native_id = str(row[0])
        fixture_id = row[1]
        home_score = None if row[3] is None else int(row[3])
        away_score = None if row[4] is None else int(row[4])
        records.append(
            Record(
                provider=provider_code,
                subject_kind="PROVIDER_RECORD",
                subject_id=native_id,
                native_id=native_id,
                fixture_id=fixture_id,
                source_path=f"observations/{provider_code}",
                raw_status=str(row[5] or "UNKNOWN"),
                stored_home=home_score,
                stored_away=away_score,
                stored_kickoff=row[2],
            )
        )
    return records


def _compare_independent_scores(
    connection: Connection[Any],
    provider_code: str,
    policy: Policy,
    records: list[Record],
) -> list[Finding]:
    """Flag contradictions against independent finished observations on the same fixture."""
    fixture_ids = [r.fixture_id for r in records if r.fixture_id is not None and r.stored_home is not None]
    if not fixture_ids:
        return []
    rows = connection.execute(
        """SELECT DISTINCT ON (canonical_fixture_id, provider_code)
                  canonical_fixture_id, provider_code, home_score, away_score, observation_id
             FROM football.product_provider_fixture_observations
            WHERE canonical_fixture_id = ANY(%s)
              AND provider_code <> %s
              AND canonical_status = 'FINISHED'
              AND home_score IS NOT NULL
              AND away_score IS NOT NULL
            ORDER BY canonical_fixture_id, provider_code, observed_at DESC, observation_id DESC""",
        (fixture_ids, provider_code),
    ).fetchall()

    by_fixture: dict[Any, list[IndependentValue]] = {}
    for f_id, other_provider, home, away, obs_id in rows:
        if not policy.independent(provider_code, str(other_provider)):
            continue
        by_fixture.setdefault(f_id, []).append(
            IndependentValue(
                provider=str(other_provider),
                source=DATABASE,
                relation="INDEPENDENT",
                home=int(home),
                away=int(away),
                reference=str(obs_id),
            )
        )

    findings: list[Finding] = []
    for rec in records:
        if rec.fixture_id is None or rec.stored_home is None or rec.stored_away is None:
            continue
        for other in by_fixture.get(rec.fixture_id, ()):
            if (other.home, other.away) != (rec.stored_home, rec.stored_away):
                findings.append(
                    Finding(
                        check="SCORE_CONTRADICTION",
                        subject_kind=rec.subject_kind,
                        subject_id=rec.subject_id,
                        status="SUSPECTED",
                        layer="UPSTREAM",
                        scope_key=f"provider:{provider_code}",
                        detail={
                            "provider_score": [rec.stored_home, rec.stored_away],
                            "other_provider": other.provider,
                            "other_score": [other.home, other.away],
                        },
                    )
                )
    return findings


def assess_registered_provider(
    connection: Connection[Any],
    provider_code: str,
    policy: Policy,
    *,
    actor: str,
    kind: str = FULL,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run a generic observation-based integrity assessment for any registered provider."""
    watermark = now or datetime.now(UTC)

    def body() -> dict[str, Any]:
        records = _load_generic_records(connection, provider_code)
        findings = _compare_independent_scores(connection, provider_code, policy, records)
        return {
            "records": records,
            "findings": findings,
            "assessed": {r.subject_id for r in records},
            "watermark": watermark,
            "operational": engine.Operational(),
            "summary": {"adapter": "generic_observations", "record_count": len(records)},
        }

    return of_assessment.persisted(
        connection,
        policy,
        body,
        provider=provider_code,
        kind=kind,
        actor=actor,
        population_definition={
            "provider": provider_code,
            "subject": "latest product_provider_fixture_observations per provider_match_id",
        },
    )


def assess_provider(
    connection: Connection[Any],
    provider_code: str,
    policy: Policy,
    *,
    actor: str,
    kind: str = FULL,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Dispatch to a specialized adapter when available, else the generic observation adapter."""
    if provider_code == "openfootball":
        return of_assessment.assess(connection, policy=policy, actor=actor, kind=kind, now=now)
    if provider_code == "soccervital":
        return soccervital.assess(connection, policy=policy, actor=actor)
    return assess_registered_provider(
        connection, provider_code, policy, actor=actor, kind=kind, now=now
    )


def assess_all_providers(
    connection: Connection[Any],
    policy: Policy,
    *,
    actor: str,
    kind: str = FULL,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Assess every registered provider; record per-provider errors without aborting others."""
    results: list[dict[str, Any]] = []
    for code in list_registered_providers(connection):
        try:
            outcome = assess_provider(connection, code, policy, actor=actor, kind=kind, now=now)
            results.append({"provider_code": code, "status": "COMPLETED", "result": outcome})
        except Exception as exc:  # pragma: no cover - defensive isolation across providers
            results.append({"provider_code": code, "status": "FAILED", "error": str(exc)})
    return results
