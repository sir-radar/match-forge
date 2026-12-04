"""Missing and disputed final results, read from their domain owners.

Missing-result and reschedule review rows come from ``football.product_result_recovery_inventory``
and the durable per-provider ``product_result_recovery_state``. Recovery itself runs
through the existing RESULT_RECOVERY worker; this module never requests provider
data and never treats a completed request as a recovered result.

Disputed results are the open ``result_review`` cases (``football.result_review``).
Closed cases leave the list unless their status is selected; History keeps them.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection

from football.product.resolution_dispositions import not_terminal, with_dispositions
from football.product.result_recovery import (
    _EXACT_MAPPING,
    EXHAUSTED_WINDOW_DETAIL,
    OUTSIDE_WINDOW,
    RECOVERY_PROVIDERS,
)
from football.product.result_review import REVIEW_ROWS

# One classification per fixture, most decisive first. Keys are stable codes.
CLASSIFICATION = """CASE
    WHEN c.recovery_reason='AWAITING_RESCHEDULE' THEN 'AWAITING_RESCHEDULE'
    WHEN running.run_id IS NOT NULL THEN 'IN_PROGRESS'
    WHEN 'RESULT_CONFLICT'=ANY(s.outcomes) THEN 'RESULT_CONFLICT'
    WHEN 'QUALIFICATION_FAILED'=ANY(s.outcomes) THEN 'EVIDENCE_UNQUALIFIED'
    WHEN c.identity_status<>'VERIFIED' THEN 'IDENTITY_NOT_VERIFIED'
    WHEN NOT routed.ok THEN 'CAPABILITY_UNSUPPORTED'
    WHEN 'IDENTITY_UNRESOLVED'=ANY(s.outcomes) THEN 'IDENTITY_NOT_VERIFIED'
    WHEN s.checked=0 THEN 'NOT_YET_CHECKED'
    WHEN s.checked<cardinality(routed.providers) THEN 'RECHECK_DUE'
    WHEN s.window_expired THEN 'PROVIDER_WINDOW_EXPIRED'
    WHEN s.exhausted THEN 'GENUINELY_UNAVAILABLE'
    WHEN s.basis_unavailable THEN 'GENUINELY_UNAVAILABLE'
    WHEN s.next_check_at<=statement_timestamp() THEN 'RECHECK_DUE'
    WHEN 'PROVIDER_RATE_LIMITED'=ANY(s.outcomes) THEN 'RATE_LIMITED'
    WHEN 'NOT_YET_PUBLISHED'=ANY(s.outcomes) THEN 'RESULT_NOT_PUBLISHED'
    WHEN 'NOT_RETURNED'=ANY(s.outcomes) THEN 'NO_RECORDS_RETURNED'
    WHEN 'PROVIDER_UNAVAILABLE'=ANY(s.outcomes) THEN 'REQUEST_FAILED_RETRYING'
    ELSE 'RECHECK_DUE' END"""

RESULT_CASES = (
    f"""
WITH c AS (SELECT * FROM football.product_result_recovery_inventory),
running AS MATERIALIZED (
    SELECT r.parameters->>'fixture_id' AS fixture_key,r.run_id
    FROM football.product_sync_run_lane_claims lane
    JOIN football.product_sync_runs r USING (run_id)
    WHERE lane.lane='RESULT_RECOVERY' AND r.sync_type='RESULT_RECOVERY'
      AND r.status IN ('QUEUED','RUNNING')
), cases AS (
    SELECT 'result:'||c.fixture_id AS case_key,'result' AS kind,c.fixture_id,
           home.name||' vs '||away.name AS name,comp.name AS competition,
           c.kickoff_at,c.status AS fixture_status,c.identity_status,c.recovery_reason,
           routed.providers,routed.ok AS routed,s.outcomes,s.last_checked_at,s.next_check_at,
           s.detail,running.run_id AS running_run_id,
           {CLASSIFICATION} AS status,true AS open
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
        SELECT array_agg(outcome ORDER BY provider_code) AS outcomes,count(*) AS checked,
               max(last_checked_at) AS last_checked_at,min(next_check_at) AS next_check_at,
               bool_and(outcome IN ('PROVIDER_UNAVAILABLE','RESULT_UNAVAILABLE')
                        AND (starts_with(coalesce(detail,''),'{OUTSIDE_WINDOW}')
                             OR starts_with(coalesce(detail,''),'{EXHAUSTED_WINDOW_DETAIL}')))
                   AS window_expired,
               bool_and(outcome='SCORE_BASIS_UNAVAILABLE') AS basis_unavailable,
               -- Every provider reached the recovery horizon without a final.
               bool_and(outcome='RESULT_UNAVAILABLE') AS exhausted,
               jsonb_object_agg(provider_code,jsonb_build_object('outcome',outcome,
                   'attempts',attempts,'detail',detail,'next_check_at',next_check_at))
                   AS detail
        FROM football.product_result_recovery_state s
        WHERE s.fixture_id=c.fixture_id AND s.purpose='RECOVERY'
          AND s.provider_code=ANY(routed.providers)
    ) s ON true
    LEFT JOIN running ON running.fixture_key=c.fixture_id::text
    UNION ALL{REVIEW_ROWS}), filtered AS (
    SELECT * FROM cases WHERE (%(provider)s='' OR %(provider)s=ANY(providers))
      AND (%(status)s='' OR status=%(status)s) AND (open OR %(status)s<>'')
      AND (%(q)s='' OR position(lower(%(q)s) IN lower(name||' '||competition))>0)
      AND """
    + not_terminal("cases")
    + """
)
"""
)


def results_page(connection: Connection[Any], query: dict[str, Any]) -> dict[str, Any]:
    params = {key: query.get(key, "") for key in ("provider", "status", "q")}
    page, size = query.get("page", 1), query.get("page_size", 20)
    params.update(limit=size, offset=(page - 1) * size, recovery_providers=list(RECOVERY_PROVIDERS))
    rows = connection.execute(
        with_dispositions(connection, RESULT_CASES)
        + """, counted AS (SELECT status,count(*) AS n FROM filtered GROUP BY status)
        SELECT (SELECT coalesce(jsonb_object_agg(status,n),'{}') FROM counted),
               (SELECT coalesce(jsonb_agg(to_jsonb(p)),'[]') FROM (
                   SELECT * FROM filtered
                   ORDER BY (kind='result_review' AND open) DESC,kickoff_at DESC,case_key
                   LIMIT %(limit)s OFFSET %(offset)s) p)""",
        params,
    ).fetchone()
    assert rows is not None
    counts, items = rows
    for item in items:
        item["provider"] = ",".join(item.get("providers") or [])
        item["reason"] = item["recovery_reason"]
        item["due"] = item["status"] in {"NOT_YET_CHECKED", "RECHECK_DUE"}
        item["in_progress"] = (
            item["running_run_id"] is not None and item["status"] != "AWAITING_RESCHEDULE"
        )
    return {
        "items": items,
        "page": page,
        "page_size": size,
        "total": sum(counts.values()),
        "counts": counts,
        "groups": [],
        "scope": "CURRENT_RESULT_RECOVERY_CANDIDATES_AND_OPEN_RESULT_REVIEWS; includes fixtures "
        "awaiting reschedule. Recovered results "
        "and closed reviews leave this list",
    }
