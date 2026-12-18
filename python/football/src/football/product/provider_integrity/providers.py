"""Stage 23: Provider-independent integrity assessment dispatcher across all registered providers.

Reuses dedicated adapters (``openfootball`` and ``soccervital``) without duplicating them,
and assesses every other registered provider in ``football.providers`` using the shared
``engine`` / ``checks`` / ``policies`` pipeline across ``product_provider_fixture_observations``,
``match_observations``, and ``match_provider_mappings`` joined with ``product_fixtures``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg import Connection

from football.product.provider_integrity import engine, soccervital
from football.product.provider_integrity import openfootball as of_assessment
from football.product.provider_integrity.checks import (
    DATABASE,
    FULL,
    SAME_FIXTURE,
    Context,
    Finding,
    IndependentValue,
    Record,
    score_contradiction,
)
from football.product.provider_integrity.policies import Policy

SPECIALIZED_ADAPTERS = ("openfootball", "soccervital")
_TEST_ARTIFACT_PROVIDER_RE = re.compile(r"^provider_(?:sprint2_)?[0-9a-f]{32}$")
_LIFECYCLE_STATUS_MAP = {
    "completed": "FINISHED",
    "scheduled": "SCHEDULED",
    "in_progress": "LIVE",
    "postponed": "POSTPONED",
    "cancelled": "CANCELLED",
    "abandoned": "ABANDONED",
}


def is_test_artifact_provider(provider_code: str) -> bool:
    """Return True for orphaned Aug-Sep 2026 UUID test-artifact provider codes."""
    return bool(_TEST_ARTIFACT_PROVIDER_RE.match(provider_code))


def list_registered_providers(
    connection: Connection[Any],
    *,
    include_test_artifacts: bool = False,
) -> list[str]:
    """Return every provider code registered in ``football.providers`` in deterministic order."""
    rows = connection.execute("SELECT code FROM football.providers ORDER BY code").fetchall()
    codes = [str(row[0]) for row in rows]
    if include_test_artifacts:
        return codes
    return [code for code in codes if not is_test_artifact_provider(code)]


def _normalize_lifecycle_status(raw: Any) -> str:
    if raw is None:
        return "UNKNOWN"
    text = str(raw).strip()
    if not text:
        return "UNKNOWN"
    return _LIFECYCLE_STATUS_MAP.get(text.lower(), text.upper())


def _load_generic_records_with_sources(
    connection: Connection[Any],
    provider_code: str,
) -> tuple[list[Record], list[str]]:
    """Load latest normalized fixture records for a provider across available sources."""
    sources: list[str] = []
    obs_rows = connection.execute(
        """SELECT DISTINCT ON (provider_match_id)
                  provider_match_id, canonical_fixture_id, kickoff_at,
                  home_score, away_score, canonical_status
             FROM football.product_provider_fixture_observations
            WHERE provider_code = %s
            ORDER BY provider_match_id, observed_at DESC, observation_id DESC""",
        (provider_code,),
    ).fetchall()
    if obs_rows:
        sources.append("product_provider_fixture_observations")
        records: list[Record] = []
        for row in obs_rows:
            native_id = str(row[0])
            records.append(
                Record(
                    provider=provider_code,
                    subject_kind="PROVIDER_RECORD",
                    subject_id=native_id,
                    native_id=native_id,
                    source_path=f"observations/{provider_code}",
                    fixture_id=row[1],
                    kickoff_at=row[2],
                    precision="EXACT" if row[2] is not None else None,
                    home_goals=None if row[3] is None else int(row[3]),
                    away_goals=None if row[4] is None else int(row[4]),
                    raw_status=str(row[5] or "UNKNOWN"),
                )
            )
        return records, sources

    records = []
    seen_native_ids: set[str] = set()

    mo_rows = connection.execute(
        """SELECT DISTINCT ON (mo.provider_match_id)
                  mo.provider_match_id, mo.match_id, mo.kickoff_at,
                  mo.home_score, mo.away_score, mo.lifecycle
             FROM football.match_observations mo
             JOIN football.providers p ON p.id = mo.provider_id
            WHERE p.code = %s
            ORDER BY mo.provider_match_id, mo.known_from DESC, mo.id DESC""",
        (provider_code,),
    ).fetchall()
    if mo_rows:
        sources.append("match_observations")
        for row in mo_rows:
            native_id = str(row[0])
            seen_native_ids.add(native_id)
            records.append(
                Record(
                    provider=provider_code,
                    subject_kind="PROVIDER_RECORD",
                    subject_id=native_id,
                    native_id=native_id,
                    source_path=f"match_observations/{provider_code}",
                    fixture_id=row[1],
                    kickoff_at=row[2],
                    precision="EXACT" if row[2] is not None else None,
                    home_goals=None if row[3] is None else int(row[3]),
                    away_goals=None if row[4] is None else int(row[4]),
                    raw_status=_normalize_lifecycle_status(row[5]),
                )
            )

    map_rows = connection.execute(
        """SELECT DISTINCT ON (mm.provider_match_id)
                  mm.provider_match_id, pf.fixture_id, pf.kickoff_at,
                  pf.home_score, pf.away_score, pf.status
             FROM football.match_provider_mappings mm
             JOIN football.providers p ON p.id = mm.provider_id
             JOIN football.product_fixtures pf ON pf.fixture_id = mm.match_id
            WHERE p.code = %s
            ORDER BY mm.provider_match_id, pf.kickoff_at DESC NULLS LAST""",
        (provider_code,),
    ).fetchall()
    added_from_maps = False
    for row in map_rows:
        native_id = str(row[0])
        if native_id in seen_native_ids:
            continue
        added_from_maps = True
        seen_native_ids.add(native_id)
        records.append(
            Record(
                provider=provider_code,
                subject_kind="PROVIDER_RECORD",
                subject_id=native_id,
                native_id=native_id,
                source_path=f"match_provider_mappings/{provider_code}",
                fixture_id=row[1],
                kickoff_at=row[2],
                precision="EXACT" if row[2] is not None else None,
                home_goals=None if row[3] is None else int(row[3]),
                away_goals=None if row[4] is None else int(row[4]),
                raw_status=str(row[5] or "UNKNOWN"),
            )
        )
    if added_from_maps:
        sources.append("match_provider_mappings_product_fixtures")

    return records, sources


def _load_generic_records(connection: Connection[Any], provider_code: str) -> list[Record]:
    records, _ = _load_generic_records_with_sources(connection, provider_code)
    return records


def _attach_independent_scores(
    connection: Connection[Any],
    provider_code: str,
    policy: Policy,
    records: list[Record],
) -> None:
    """Attach independent finished observations/fixtures on the same canonical fixture."""
    fixture_ids = list(
        {r.fixture_id for r in records if r.fixture_id is not None and r.home_goals is not None}
    )
    if not fixture_ids:
        return
    rows = connection.execute(
        """SELECT DISTINCT ON (canonical_fixture_id, provider_code)
                  canonical_fixture_id, provider_code, observation_id, kickoff_at,
                  home_score, away_score
             FROM football.product_provider_fixture_observations
            WHERE canonical_fixture_id = ANY(%s)
              AND provider_code <> %s
              AND canonical_status = 'FINISHED'
              AND home_score IS NOT NULL
              AND away_score IS NOT NULL
            ORDER BY canonical_fixture_id, provider_code, observed_at DESC, observation_id DESC""",
        (fixture_ids, provider_code),
    ).fetchall()

    by_fixture: dict[Any, list[IndependentValue]] = defaultdict(list)
    seen_pairs: set[tuple[Any, str]] = set()
    for f_id, other_provider, obs_id, kickoff_at, home, away in rows:
        other = str(other_provider)
        if kickoff_at is None or not policy.independent(provider_code, other):
            continue
        seen_pairs.add((f_id, other))
        by_fixture[f_id].append(
            IndependentValue(
                provider=other,
                reference=str(obs_id),
                relation=SAME_FIXTURE,
                derivation=DATABASE,
                kickoff_at=kickoff_at,
                precision="EXACT",
                home_goals=int(home),
                away_goals=int(away),
            )
        )

    map_rows = connection.execute(
        """SELECT DISTINCT ON (mm.match_id, p.code)
                  mm.match_id, p.code, mm.provider_match_id, pf.kickoff_at,
                  pf.home_score, pf.away_score
             FROM football.match_provider_mappings mm
             JOIN football.providers p ON p.id = mm.provider_id
             JOIN football.product_fixtures pf ON pf.fixture_id = mm.match_id
            WHERE mm.match_id = ANY(%s)
              AND p.code <> %s
              AND pf.home_score IS NOT NULL
              AND pf.away_score IS NOT NULL
              AND pf.status = 'FINISHED'
            ORDER BY mm.match_id, p.code, pf.kickoff_at DESC NULLS LAST""",
        (fixture_ids, provider_code),
    ).fetchall()
    for f_id, other_provider, native_ref, kickoff_at, home, away in map_rows:
        other = str(other_provider)
        if (f_id, other) in seen_pairs:
            continue
        if kickoff_at is None or not policy.independent(provider_code, other):
            continue
        seen_pairs.add((f_id, other))
        by_fixture[f_id].append(
            IndependentValue(
                provider=other,
                reference=str(native_ref),
                relation=SAME_FIXTURE,
                derivation=DATABASE,
                kickoff_at=kickoff_at,
                precision="EXACT",
                home_goals=int(home),
                away_goals=int(away),
            )
        )

    for rec in records:
        if rec.fixture_id is not None and rec.fixture_id in by_fixture:
            rec.independent.extend(by_fixture[rec.fixture_id])


def _compare_independent_scores(
    connection: Connection[Any],
    provider_code: str,
    policy: Policy,
    records: list[Record],
    *,
    kind: str,
    watermark: datetime,
) -> dict[str, list[Finding]]:
    """Run ``checks.score_contradiction`` against independent finished observations."""
    _attach_independent_scores(connection, provider_code, policy, records)
    ctx = Context(policy, kind, watermark)
    findings: dict[str, list[Finding]] = {}
    for rec in records:
        found = score_contradiction(rec, ctx)
        if found:
            findings[rec.subject_id] = found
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
        records, data_sources = _load_generic_records_with_sources(connection, provider_code)
        findings = _compare_independent_scores(
            connection, provider_code, policy, records, kind=kind, watermark=watermark
        )
        return {
            "records": records,
            "findings": findings,
            "assessed": {r.subject_id for r in records},
            "watermark": watermark,
            "operational": engine.Operational(),
            "summary": {
                "adapter": "generic_observations",
                "record_count": len(records),
                "data_sources": data_sources,
                "input_status": "ASSESSABLE" if records else "NO_ASSESSABLE_RECORDS",
            },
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
            "subject": "latest normalized fixture records per provider_match_id",
            "sources": [
                "product_provider_fixture_observations",
                "match_observations",
                "match_provider_mappings+product_fixtures",
            ],
        },
    )


def assess_provider(
    connection: Connection[Any],
    provider_code: str,
    policy: Policy,
    *,
    actor: str,
    kind: str = FULL,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Dispatch to a specialized adapter when available, else the generic observation adapter."""
    if provider_code == "openfootball":
        if data_root is None:
            raise ValueError("openfootball assessment requires data_root")
        return of_assessment.assess(
            connection, kind=kind, policy=policy, data_root=data_root, actor=actor
        )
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
    data_root: Path | None = None,
    now: datetime | None = None,
    include_test_artifacts: bool = False,
) -> list[dict[str, Any]]:
    """Assess every registered provider; record per-provider errors without aborting others."""
    results: list[dict[str, Any]] = []
    for code in list_registered_providers(
        connection, include_test_artifacts=include_test_artifacts
    ):
        try:
            outcome = assess_provider(
                connection,
                code,
                policy,
                actor=actor,
                kind=kind,
                data_root=data_root,
                now=now,
            )
            results.append({"provider_code": code, "status": "COMPLETED", "result": outcome})
        except Exception as exc:  # pragma: no cover - defensive isolation across providers
            results.append({"provider_code": code, "status": "FAILED", "error": str(exc)})
    return results
