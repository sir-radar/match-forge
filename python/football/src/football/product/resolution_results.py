"""Missing final results as recoverable cases, read from the result-recovery owner.

Rows come from ``football.product_result_recovery_candidates`` and the durable
per-provider ``product_result_recovery_state``. Recovery itself runs through the
existing RESULT_RECOVERY worker; this module never requests provider data and
never treats a completed request as a recovered result.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection

from football.product.result_recovery import _EXACT_MAPPING, RECOVERY_PROVIDERS

# One classification per fixture, most decisive first. Keys are stable codes.
CLASSIFICATION = """CASE
    WHEN c.identity_status<>'VERIFIED' THEN 'IDENTITY_NOT_VERIFIED'
    WHEN running.run_id IS NOT NULL THEN 'IN_PROGRESS'
    WHEN NOT routed.ok THEN 'CAPABILITY_UNSUPPORTED'
    WHEN 'RESULT_CONFLICT'=ANY(s.outcomes) THEN 'RESULT_CONFLICT'
    WHEN 'QUALIFICATION_FAILED'=ANY(s.outcomes) THEN 'EVIDENCE_UNQUALIFIED'
    WHEN 'IDENTITY_UNRESOLVED'=ANY(s.outcomes) THEN 'IDENTITY_NOT_VERIFIED'
    WHEN 'SCORE_BASIS_UNAVAILABLE'=ANY(s.outcomes) THEN 'GENUINELY_UNAVAILABLE'
    WHEN s.window_expired THEN 'PROVIDER_WINDOW_EXPIRED'
    WHEN 'PROVIDER_RATE_LIMITED'=ANY(s.outcomes) AND s.next_check_at>statement_timestamp()
        THEN 'RATE_LIMITED'
    WHEN 'PROVIDER_UNAVAILABLE'=ANY(s.outcomes) AND s.next_check_at>statement_timestamp()
        THEN 'REQUEST_FAILED_RETRYING'
    WHEN s.outcomes IS NOT NULL AND s.next_check_at>statement_timestamp()
        THEN 'NO_RECORDS_RETURNED'
    WHEN s.outcomes IS NOT NULL THEN 'RECHECK_DUE'
    ELSE 'NOT_YET_CHECKED' END"""

RESULT_CASES = f"""
WITH c AS (SELECT * FROM football.product_result_recovery_candidates),
cases AS (
    SELECT 'result:'||c.fixture_id AS case_key,'result' AS kind,c.fixture_id,
           home.name||' vs '||away.name AS name,comp.name AS competition,
           c.kickoff_at,c.status AS fixture_status,c.identity_status,c.recovery_reason,
           routed.providers,routed.ok AS routed,s.outcomes,s.last_checked_at,s.next_check_at,
           s.detail,running.run_id AS running_run_id,
           {CLASSIFICATION} AS status
    FROM c JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
    JOIN football.product_teams home ON home.team_id=f.home_team_id
    JOIN football.product_teams away ON away.team_id=f.away_team_id
    JOIN football.product_competitions comp ON comp.competition_id=f.competition_id
    CROSS JOIN LATERAL (
        SELECT coalesce(array_agg(DISTINCT p.code ORDER BY p.code),'{{}}') AS providers,
               count(*)>0 AS ok
        FROM football.match_provider_mappings m JOIN football.providers p ON p.id=m.provider_id
        WHERE m.match_id=c.fixture_id AND p.code=ANY(%(recovery_providers)s) AND {_EXACT_MAPPING}
    ) routed
    LEFT JOIN LATERAL (
        SELECT array_agg(outcome ORDER BY provider_code) AS outcomes,
               max(last_checked_at) AS last_checked_at,min(next_check_at) AS next_check_at,
               -- Every provider refused the date under its plan: no retry will help.
               bool_and(outcome='PROVIDER_UNAVAILABLE'
                        AND detail LIKE 'OUTSIDE_PROVIDER_DATE_WINDOW%%') AS window_expired,
               jsonb_object_agg(provider_code,jsonb_build_object('outcome',outcome,
                   'attempts',attempts,'detail',detail,'next_check_at',next_check_at))
                   AS detail
        FROM football.product_result_recovery_state s WHERE s.fixture_id=c.fixture_id
    ) s ON true
    LEFT JOIN LATERAL (
        SELECT r.run_id FROM football.product_sync_runs r
        WHERE r.sync_type='RESULT_RECOVERY' AND r.status IN ('QUEUED','RUNNING')
          AND r.parameters->>'fixture_id'=c.fixture_id::text LIMIT 1
    ) running ON true
), filtered AS (
    SELECT * FROM cases WHERE (%(provider)s='' OR %(provider)s=ANY(providers))
      AND (%(status)s='' OR status=%(status)s)
      AND (%(q)s='' OR position(lower(%(q)s) IN lower(name||' '||competition))>0)
)
"""


def results_page(connection: Connection[Any], query: dict[str, Any]) -> dict[str, Any]:
    params = {key: query.get(key, "") for key in ("provider", "status", "q")}
    page, size = query.get("page", 1), query.get("page_size", 20)
    params.update(limit=size, offset=(page - 1) * size, recovery_providers=list(RECOVERY_PROVIDERS))
    rows = connection.execute(
        RESULT_CASES
        + """, counted AS (SELECT status,count(*) AS n FROM filtered GROUP BY status)
        SELECT (SELECT coalesce(jsonb_object_agg(status,n),'{}') FROM counted),
               (SELECT coalesce(jsonb_agg(to_jsonb(p)),'[]') FROM (
                   SELECT * FROM filtered ORDER BY kickoff_at DESC,fixture_id
                   LIMIT %(limit)s OFFSET %(offset)s) p)""",
        params,
    ).fetchone()
    assert rows is not None
    counts, items = rows
    for item in items:
        item["provider"] = ",".join(item.get("providers") or [])
        item["reason"] = item["recovery_reason"]
        item["due"] = item["status"] in {"NOT_YET_CHECKED", "RECHECK_DUE"}
        item["in_progress"] = item["running_run_id"] is not None
    return {
        "items": items,
        "page": page,
        "page_size": size,
        "total": sum(counts.values()),
        "counts": counts,
        "groups": [],
        "scope": "CURRENT_RESULT_RECOVERY_CANDIDATES; recovered results leave this list",
    }
