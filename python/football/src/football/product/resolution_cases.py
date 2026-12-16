"""Read-only, paginated operational cases over the existing domain owners."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import sha256_json
from football.product.fixture_same_event import same_event_case
from football.product.identity_admission import RetainedIdentityVerifier
from football.product.resolution_data import data_detail
from football.product.resolution_dispositions import (
    DISPOSITION_HISTORY,
    dispositions_ready,
    not_terminal,
    with_dispositions,
)
from football.product.resolution_errors import case_not_found, invalid_request
from football.product.resolution_external import (
    EXTERNAL_CASES,
    external_case_evidence,
    external_detail,
)
from football.product.resolution_external_bulk import attach_proposals
from football.product.resolution_guidance import case_guidance
from football.product.resolution_identity import mapping_detail
from football.product.result_review import detail as result_review_detail

# Statuses that need an action now. Active tabs list only these unless a status filter
# names another one; closed records stay in History and behind that explicit filter.
HISTORY_COUNT_CAP = 10_000

OPEN_STATUSES = {
    "identity": ("CONTRADICTORY", "NEEDS_REVIEW", "UNRESOLVED", "BLOCKED"),
    "fixtures": ("CONTRADICTORY", "REVIEW_REQUIRED", "NEEDS_REVIEW", "BLOCKED"),
    "external": ("NEEDS_REVIEW", "UNMATCHED"),
}


def requires_attention(view: str, cases: str = "cases") -> str:
    """SQL predicate over ``status``: open cases unless a status filter is given.

    ``closed`` keeps every status; only the overview sets it, to count verified records.
    Terminal cases are excluded either way.
    """
    statuses = ",".join(f"'{status}'" for status in OPEN_STATUSES[view])
    return f"({not_terminal(cases)} AND (%(status)s<>'' OR %(closed)s OR status IN ({statuses})))"


MAPPING_CASES = (
    """
WITH mappings AS (
    SELECT 'team' AS kind,m.id,m.team_id AS canonical_id,p.code AS provider,
           m.provider_team_id AS provider_entity_id,t.name,t.country,m.source_snapshot_id,
           m.mapping_method,m.valid_from,m.valid_to
    FROM football.team_provider_mappings m JOIN football.providers p ON p.id=m.provider_id
    LEFT JOIN football.product_teams t ON t.team_id=m.team_id
    UNION ALL
    SELECT 'competition',m.id,m.competition_id,p.code,m.provider_competition_id,t.name,t.country,
           m.source_snapshot_id,m.mapping_method,m.valid_from,m.valid_to
    FROM football.competition_provider_mappings m JOIN football.providers p ON p.id=m.provider_id
    LEFT JOIN football.product_competitions t ON t.competition_id=m.competition_id
), current_cases AS (
    SELECT m.*,m.kind||':'||m.id AS case_key,
           CASE WHEN {suspended_check} THEN 'QUARANTINED'
                WHEN a.disposition='CONTRADICTORY' THEN 'CONTRADICTORY'
                WHEN a.disposition='REVOKED' THEN 'BLOCKED'
                WHEN football.product_mapping_trusted(m.kind,m.id,a.canonical_id)
                    THEN 'VERIFIED'
                WHEN a.reason='RETAINED_SOURCE_EVIDENCE_REQUIRED' THEN 'BLOCKED'
                WHEN a.disposition IN ('ORIGIN_ANCHOR','CROSSWALK') THEN 'NEEDS_REVIEW'
                ELSE 'UNRESOLVED' END AS status,
           coalesce(a.reason,'ADMISSION_OR_REVIEW_EVIDENCE_REQUIRED') AS reason,
           a.decision_id,a.canonical_id AS effective_canonical_id
    FROM mappings m LEFT JOIN LATERAL (
        SELECT * FROM football.product_identity_admissions a
        WHERE a.entity_type=m.kind AND a.mapping_id=m.id AND decided_at<=transaction_timestamp()
        ORDER BY decided_at DESC,decision_id DESC LIMIT 1
    ) a ON true WHERE (m.valid_from IS NULL OR m.valid_from<=transaction_timestamp())
                   AND (m.valid_to IS NULL OR m.valid_to>transaction_timestamp())
), filtered AS (
    SELECT * FROM current_cases WHERE (%(provider)s='' OR provider=%(provider)s)
      AND (%(status)s='' OR status=%(status)s) AND (%(kind)s='' OR kind=%(kind)s)
      AND (%(q)s='' OR position(lower(%(q)s) IN lower(
          coalesce(name,'')||' '||provider_entity_id||' '||coalesce(canonical_id::text,'')||' '||
          coalesce(country,'')||' '||reason))>0)
      AND """
    + requires_attention("identity", "current_cases")
    + """
)
"""
)

# Unproven provider competitions (#505), added once their migration exists.
ALIGNMENT_CASES = """
    UNION ALL
    -- A provider competition that names teams of a competition with missing finals
    -- but whose schedule did not prove one identity (#505). It has no mapping yet.
    SELECT 'provider_competition',NULL::uuid,a.candidate_competition_id,a.provider_code,
           a.provider_competition_id,a.provider_competition_name,c.country,NULL::uuid,
           'schedule_corroboration',a.first_checked_at,NULL::timestamptz,
           'provider_competition:'||a.provider_code||':'||a.provider_competition_id,
           CASE a.status WHEN 'CONFLICTING' THEN 'CONTRADICTORY' ELSE 'UNRESOLVED' END,
           a.reason,NULL::uuid,a.candidate_competition_id
    FROM football.product_provider_competition_alignments a
    LEFT JOIN football.product_competitions c ON c.competition_id=a.candidate_competition_id
    WHERE a.status<>'ALIGNED' AND a.checked_at<=transaction_timestamp()
      AND NOT EXISTS (
          SELECT 1 FROM football.competition_provider_mappings m
          JOIN football.providers p ON p.id=m.provider_id
          WHERE p.code=a.provider_code AND m.provider_competition_id=a.provider_competition_id
            AND m.valid_to IS NULL
      )
"""


def suspended_providers_ready(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT to_regclass('football.provider_admission_current') IS NOT NULL"
    ).fetchone()
    return bool(row and row[0])


def identity_cases(connection: Connection[Any]) -> str:
    """The identity view's cases, with provider-competition alignments when stored."""
    suspended = (
        "EXISTS (SELECT 1 FROM football.provider_admission_current pa "
        "WHERE pa.provider_code=m.provider AND pa.kind='TRUST' "
        "AND pa.scope_kind='PROVIDER' AND pa.state='SUSPENDED')"
        if suspended_providers_ready(connection)
        else "false"
    )
    sql = MAPPING_CASES.replace("{suspended_check}", suspended)
    row = connection.execute(
        "SELECT to_regclass('football.product_provider_competition_alignments')"
    ).fetchone()
    if not (row and row[0]):
        return sql
    return sql.replace("), filtered AS (", ALIGNMENT_CASES + "), filtered AS (", 1)


# Each native's latest decision, kept by a trigger in the decision's own
# transaction (V3 R12). The snapshot sees a decision and its row together.
NATIVE_LATEST = """latest AS (
    SELECT provider_code,provider_match_id,disposition,reason,candidate_fixture_id,
           source_snapshot_id,decision_id,observed_at
    FROM football.native_latest_mapping_decisions
    WHERE (%(provider)s='' OR provider_code=%(provider)s)
)"""

# V3 R08_ID: each native's effective identity state decides whether it is
# contradicted. The latest decision is shown, except while a contradiction is
# open (a later review never hides it) or after reconciliation closed it. Only
# CONTRADICTED and RECONCILED states (about 3,300, through their state index)
# reach the decision table; every other native is read from the latest-decision
# read model, so the read stays as narrow as that model.
NATIVE_EFFECTIVE = """latest AS (
    SELECT l.provider_code,l.provider_match_id,l.disposition,l.reason,l.candidate_fixture_id,
           l.source_snapshot_id,l.decision_id,l.observed_at
    FROM football.native_latest_mapping_decisions l
    WHERE (%(provider)s='' OR l.provider_code=%(provider)s)
      AND NOT EXISTS (
          SELECT 1 FROM football.native_identity_states s
          WHERE s.state IN ('CONTRADICTED','RECONCILED')
            AND s.provider_code=l.provider_code AND s.provider_match_id=l.provider_match_id)
    UNION ALL
    SELECT s.provider_code,s.provider_match_id,
           CASE WHEN s.state='RECONCILED' THEN 'RESOLVED' ELSE e.disposition END,
           e.reason,e.candidate_fixture_id,e.source_snapshot_id,e.decision_id,e.observed_at
    FROM football.native_identity_states s
    JOIN football.product_provider_mapping_decisions e ON e.decision_id=s.effective_decision_id
    WHERE s.state IN ('CONTRADICTED','RECONCILED')
      AND (%(provider)s='' OR s.provider_code=%(provider)s)
)"""

# Schemas before the read model: advance by native key using the match index and
# return its latest decision in that same probe.
LATEST_BY_SKIP_SCAN = """latest AS (
    (SELECT provider_code,provider_match_id,disposition,reason,candidate_fixture_id,
            source_snapshot_id,decision_id,observed_at
     FROM football.product_provider_mapping_decisions
     WHERE created_at<=transaction_timestamp()
       AND (%(provider)s='' OR provider_code=%(provider)s)
     ORDER BY provider_code,provider_match_id,observed_at DESC,decision_id DESC LIMIT 1)
    UNION ALL
    SELECT next.* FROM latest CROSS JOIN LATERAL (
        SELECT d.provider_code,d.provider_match_id,d.disposition,d.reason,d.candidate_fixture_id,
               d.source_snapshot_id,d.decision_id,d.observed_at
        FROM football.product_provider_mapping_decisions d
        WHERE d.created_at<=transaction_timestamp()
          AND ((%(provider)s='' AND (d.provider_code,d.provider_match_id)>
                                   (latest.provider_code,latest.provider_match_id))
               OR (%(provider)s<>'' AND d.provider_code=%(provider)s
                                    AND d.provider_match_id>latest.provider_match_id))
        ORDER BY d.provider_code,d.provider_match_id,d.observed_at DESC,d.decision_id DESC LIMIT 1
    ) next
)"""


# {latest_cte} is one of the two above. The status filter must still run after
# finding the latest row.
# A review or contradiction is RESOLVED once the native's latest observation is bound
# to a VERIFIED fixture, directly or through the representative of a resolved
# duplicate, that is not quarantined: the case has no remaining action.
FIXTURE_CASES = (
    """
WITH RECURSIVE {latest_cte}, bound AS MATERIALIZED (
    -- The latest observation of each native under review, found in one pass: a
    -- correlated probe per native took 0.3 ms each, 16 s of a 24 s page at 56,000
    -- natives. Ties on observed_at go to the later observation (uuidv7), the order of
    -- product_provider_fixture_latest_idx; the probe picked one arbitrarily.
    SELECT DISTINCT ON (o.provider_code,o.provider_match_id)
           o.provider_code,o.provider_match_id,o.canonical_fixture_id,o.kickoff_at
    FROM football.product_provider_fixture_observations o
    JOIN latest r ON r.provider_code=o.provider_code AND r.provider_match_id=o.provider_match_id
    WHERE r.disposition IN ('REVIEW_REQUIRED','CONTRADICTORY')
      AND o.observed_at<=transaction_timestamp()
    ORDER BY o.provider_code,o.provider_match_id,o.observed_at DESC,o.observation_id DESC
), settled AS MATERIALIZED (
    SELECT b.provider_code,b.provider_match_id,f.identity_status FROM bound b
    LEFT JOIN football.fixture_identity_resolutions dr
      ON dr.member_fixture_id=b.canonical_fixture_id AND dr.active
     AND dr.resolution_status='DUPLICATE_RESOLVED'
    JOIN football.product_fixtures f
      ON f.fixture_id=coalesce(dr.representative_fixture_id,b.canonical_fixture_id)
    LEFT JOIN football.fixture_identity_resolutions q
      ON q.member_fixture_id=f.fixture_id AND q.active
     AND q.resolution_status IN ('AMBIGUOUS_QUARANTINED','IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
    WHERE f.identity_status IN ('VERIFIED','PROVISIONAL') AND q.member_fixture_id IS NULL
), native AS MATERIALIZED (
    -- Materialized so each native's status is computed once, not again per reference.
    SELECT 'fixture:'||latest.provider_code||':'||latest.provider_match_id AS case_key,
           'fixture' AS kind,latest.provider_code AS provider,latest.provider_match_id AS name,
           CASE WHEN disposition='CONTRADICTORY' AND settled.identity_status='VERIFIED'
                THEN 'RESOLVED'
                WHEN disposition='REVIEW_REQUIRED' AND settled.provider_code IS NOT NULL
                THEN 'RESOLVED'
                WHEN disposition='REVIEW_REQUIRED' AND reason='no exact canonical candidate'
                     AND b.canonical_fixture_id IS NULL
                     AND b.kickoff_at>transaction_timestamp()+interval '14 days'
                THEN 'DEFERRED'
                ELSE disposition END AS status,
           disposition AS recorded_status,reason,candidate_fixture_id AS fixture_id,
           source_snapshot_id,decision_id,observed_at
    FROM latest LEFT JOIN settled
      ON settled.provider_code=latest.provider_code
     AND settled.provider_match_id=latest.provider_match_id
    LEFT JOIN bound b
      ON b.provider_code=latest.provider_code
     AND b.provider_match_id=latest.provider_match_id
), cases AS (
    SELECT * FROM native
    UNION ALL
    SELECT 'fixture_record:'||f.fixture_id,'fixture','',
           home.name||' vs '||away.name,
           CASE WHEN (f.identity_status='QUARANTINED' OR
                      r.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'))
                     AND {suspended_fixture}
                THEN 'QUARANTINED'
                WHEN f.identity_status='QUARANTINED' OR
                     r.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                             'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                THEN 'BLOCKED' ELSE 'NEEDS_REVIEW' END,
           f.identity_status,coalesce(r.resolution_reason,'PROVISIONAL_FIXTURE_IDENTITY'),
           f.fixture_id,NULL::uuid,NULL::uuid,f.updated_at
    FROM football.product_fixtures f JOIN football.product_teams home
        ON home.team_id=f.home_team_id JOIN football.product_teams away
        ON away.team_id=f.away_team_id
    LEFT JOIN football.fixture_identity_resolutions r
        ON r.member_fixture_id=f.fixture_id AND r.active
    WHERE (f.identity_status<>'VERIFIED' OR r.resolution_status IN (
               'AMBIGUOUS_QUARANTINED','IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'))
      AND f.updated_at<=transaction_timestamp()
      AND (r.resolution_status IS NULL OR r.resolution_status<>'DUPLICATE_RESOLVED')
    {discovery_cases}
), filtered AS (
    SELECT * FROM cases WHERE (%(provider)s='' OR provider=%(provider)s)
        AND (%(status)s='' OR status=%(status)s) AND (%(kind)s='' OR kind=%(kind)s)
        AND (%(q)s='' OR position(lower(%(q)s) IN lower(name||' '||reason||' '||case_key))>0)
        AND """
    + requires_attention("fixtures")
    + """
)
"""
)

FIXTURE_DISCOVERY_CASES = """
    UNION ALL
    SELECT 'fixture_discovery:'||d.fixture_id,'fixture_discovery','soccerway',
           home.name||' vs '||away.name,
           CASE WHEN m.match_id IS NOT NULL OR d.reason='MAPPED' THEN 'RESOLVED'
                WHEN d.reason='AMBIGUOUS_NATIVE_IDS' THEN 'REVIEW_REQUIRED'
                WHEN d.reason='CANONICAL_HISTORY_COLLISION' THEN 'BLOCKED'
                ELSE 'NEEDS_REVIEW' END,
           d.reason,d.reason,d.fixture_id,d.source_snapshot_id,NULL::uuid,d.last_attempt_at
    FROM football.product_soccerway_fixture_discovery d
    JOIN football.product_fixtures f USING (fixture_id)
    JOIN football.product_teams home ON home.team_id=f.home_team_id
    JOIN football.product_teams away ON away.team_id=f.away_team_id
    LEFT JOIN LATERAL (
        SELECT m.match_id FROM football.match_provider_mappings m
        JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
        WHERE m.match_id=d.fixture_id AND m.valid_to IS NULL AND m.mapping_confidence=1
        LIMIT 1
    ) m ON true
    WHERE d.last_attempt_at<=transaction_timestamp()
"""


def fixture_discovery_ready(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT to_regclass('football.product_soccerway_fixture_discovery') IS NOT NULL"
    ).fetchone()
    return bool(row and row[0])


def native_latest_ready(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT to_regclass('football.native_latest_mapping_decisions') IS NOT NULL"
    ).fetchone()
    return bool(row and row[0])


def native_state_ready(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT to_regclass('football.native_identity_states') IS NOT NULL"
    ).fetchone()
    return bool(row and row[0])


def fixture_cases(connection: Connection[Any]) -> str:
    discovery = FIXTURE_DISCOVERY_CASES if fixture_discovery_ready(connection) else ""
    suspended_fixture = (
        "EXISTS (SELECT 1 FROM football.match_provider_mappings m "
        "JOIN football.providers p ON p.id=m.provider_id "
        "JOIN football.provider_admission_current pa "
        "  ON pa.provider_code=p.code AND pa.kind='TRUST' "
        " AND pa.scope_kind='PROVIDER' AND pa.state='SUSPENDED' "
        "WHERE m.match_id=f.fixture_id AND m.valid_to IS NULL)"
        if suspended_providers_ready(connection)
        else "false"
    )
    if not native_latest_ready(connection):
        latest = LATEST_BY_SKIP_SCAN
    else:
        latest = NATIVE_EFFECTIVE if native_state_ready(connection) else NATIVE_LATEST
    return (
        FIXTURE_CASES.replace("{latest_cte}", latest)
        .replace("{discovery_cases}", discovery)
        .replace("{suspended_fixture}", suspended_fixture)
    )


# History rows carry light columns only; the full source record is attached to
# the returned page rows. Building JSON for every row (3.7M) timed out.
HISTORY_CASES = """
WITH cases AS (
    SELECT entity_type||':'||mapping_id AS case_key,decision_id::text AS event_id,
           provider_code AS provider,entity_type AS kind,disposition AS status,
           disposition AS action,reason,decided_at AS recorded_at,
           'product_identity_admissions' AS source
    FROM football.product_identity_admissions a WHERE decided_at<=transaction_timestamp()
    UNION ALL
    SELECT 'fixture:'||provider_code||':'||provider_match_id,decision_id::text,
           provider_code,'fixture',disposition,disposition,reason,created_at,
           'product_provider_mapping_decisions'
    FROM football.product_provider_mapping_decisions d WHERE created_at<=transaction_timestamp()
    UNION ALL
    SELECT 'fixture_record:'||member_fixture_id,
           canonical_real_fixture_id||':'||member_fixture_id||':'||resolution_version,
           '', 'fixture',resolution_status,resolution_status,resolution_reason,created_at,
           'fixture_identity_resolutions (current records)'
    FROM football.fixture_identity_resolutions r WHERE created_at<=transaction_timestamp()
), filtered AS NOT MATERIALIZED (
    SELECT * FROM cases WHERE (%(provider)s='' OR provider=%(provider)s)
      AND (%(status)s='' OR status=%(status)s) AND (%(kind)s='' OR kind=%(kind)s)
      AND (%(case_key)s='' OR case_key=%(case_key)s)
      AND (%(q)s='' OR position(lower(%(q)s) IN lower(case_key||' '||action||' '||reason))>0)
)
"""

# Evidence revisions of disputed-result cases, added once their migration exists.
RESULT_REVIEW_HISTORY = """ UNION ALL
    SELECT 'result_review:'||c.fixture_id,r.revision_id::text,
           coalesce(r.evidence->'conflicts'->0->>'provider',''),'result_review',
           'EVIDENCE_'||r.origin,'EVIDENCE_'||r.origin,
           coalesce(r.evidence->>'conflict',r.evidence->'conflicts'->0->>'kind',
                    'PROVIDER_CONFLICTS_CLEARED'),
           r.recorded_at,'product_result_review_revisions'
    FROM football.product_result_review_revisions r
    JOIN football.product_result_review_cases c USING (case_id)
    WHERE r.recorded_at<=transaction_timestamp()
"""

HISTORY_DETAIL = """CASE p.source
    WHEN 'product_identity_admissions' THEN (SELECT to_jsonb(a)
        FROM football.product_identity_admissions a WHERE a.decision_id=p.event_id::uuid)
    WHEN 'product_provider_mapping_decisions' THEN (SELECT to_jsonb(d)
        FROM football.product_provider_mapping_decisions d WHERE d.decision_id=p.event_id::uuid)
    {review_detail}
    ELSE (SELECT to_jsonb(r) FROM football.fixture_identity_resolutions r
        WHERE r.canonical_real_fixture_id=split_part(p.event_id,':',1)::uuid
          AND r.member_fixture_id=split_part(p.event_id,':',2)::uuid
          AND r.resolution_version=substring(p.event_id FROM '^[^:]+:[^:]+:(.*)$')) END"""


def case_page(connection: Connection[Any], view: str, query: dict[str, Any]) -> dict[str, Any]:
    queries: dict[str, Callable[[Connection[Any]], str]] = {
        "identity": identity_cases,
        "fixtures": fixture_cases,
        "external": lambda _: EXTERNAL_CASES,
        "history": lambda _: HISTORY_CASES,
    }
    cte = with_dispositions(connection, queries[view](connection))
    if view == "history" and review_ready(connection):
        review_sql = """ UNION ALL SELECT case_key,event_id::text,'',split_part(case_key,':',1),
            action,action,reason,recorded_at,'resolution_review_events'
            FROM football.resolution_review_events e WHERE recorded_at<=transaction_timestamp()
        """
        cte = cte.replace("), filtered AS", review_sql + "), filtered AS", 1)
    if view == "history" and result_review_ready(connection):
        cte = cte.replace("), filtered AS", RESULT_REVIEW_HISTORY + "), filtered AS", 1)
    if view == "history" and dispositions_ready(connection):
        cte = cte.replace("), filtered AS", DISPOSITION_HISTORY + "), filtered AS", 1)
    params: dict[str, Any] = {
        key: query.get(key, "") for key in ("provider", "status", "kind", "q", "case_key")
    }
    params["closed"] = False
    page, size = query.get("page", 1), query.get("page_size", 20)
    params.update(limit=size, offset=(page - 1) * size)
    order = {
        "history": "recorded_at DESC,event_id DESC",
        # Picks that need a decision come before ones already matched by policy.
        "external": "CASE status WHEN 'NEEDS_REVIEW' THEN 0 WHEN 'UNMATCHED' THEN 1 ELSE 2 END,"
        "recorded_at DESC,case_key",
        # Open cases first; verified or accepted records follow.
        "identity": "CASE status WHEN 'CONTRADICTORY' THEN 0 WHEN 'NEEDS_REVIEW' THEN 1 "
        "WHEN 'UNRESOLVED' THEN 2 WHEN 'BLOCKED' THEN 3 ELSE 4 END,provider,case_key",
        "fixtures": "CASE status WHEN 'CONTRADICTORY' THEN 0 WHEN 'BLOCKED' THEN 1 "
        "WHEN 'REVIEW_REQUIRED' THEN 2 WHEN 'NEEDS_REVIEW' THEN 3 ELSE 4 END,provider,case_key",
    }.get(view, "provider,case_key")
    # History is a 4.5M-row timeline: counting it all took 9-40 s a page, so its counts
    # stop after HISTORY_COUNT_CAP rows and the page reports total_capped.
    counted = (
        f"(SELECT status FROM filtered LIMIT {HISTORY_COUNT_CAP + 1}) capped"
        if view == "history"
        else "filtered"
    )
    # One statement evaluates the case query once for the page, counts and groups;
    # three separate statements repeated the expensive scan three times.
    row = connection.execute(
        cte
        + case_groups_cte(view)
        + """, page AS MATERIALIZED (SELECT * FROM filtered ORDER BY """
        + order
        + """ LIMIT %(limit)s OFFSET %(offset)s)
        SELECT (SELECT coalesce(jsonb_agg("""
        + (
            "to_jsonb(p)||jsonb_build_object('detail'," + history_detail(connection) + ")"
            if view == "history"
            else "to_jsonb(p)"
        )
        + " ORDER BY "
        + order
        + """),'[]') FROM page p),
               (SELECT coalesce(jsonb_object_agg(status,n),'{}') FROM (
                    SELECT status,count(*) AS n FROM """
        + counted
        + """ GROUP BY status) c),
               (SELECT coalesce(jsonb_agg(g ORDER BY ord),'[]') FROM groups g)""",
        params,
    ).fetchone()
    assert row is not None
    items, counts, groups = row
    if view == "fixtures":
        name_native_fixtures(connection, items)
    if view == "external":
        attach_proposals(connection, items)
    return {
        "items": items,
        "page": page,
        "page_size": size,
        "total": sum(counts.values()),
        "total_capped": view == "history" and sum(counts.values()) > HISTORY_COUNT_CAP,
        "counts": counts,
        "groups": [{k: v for k, v in g.items() if k != "ord"} for g in groups[:100]],
        "groups_has_more": len(groups) > 100,
        "scope": (
            "DOMAIN_DECISION_HISTORY; fixture resolutions show current records"
            if view == "history"
            else "OPEN_CASES; choose a closed status to see resolved records"
            if not query.get("status")
            else "RECORDED_DOMAIN_DECISIONS; inspect to recheck retained evidence"
        ),
    }


def name_native_fixtures(connection: Connection[Any], items: list[dict[str, Any]]) -> None:
    """Show provider fixtures by their observed teams instead of a native match ID."""
    native = [item for item in items if item["case_key"].startswith("fixture:")]
    if not native:
        return
    rows = connection.execute(
        """SELECT k.provider,k.match_id,o.provider_home_team_name,o.provider_away_team_name,
                  o.provider_competition_name,o.kickoff_at
           FROM unnest(%s::text[],%s::text[]) k(provider,match_id)
           CROSS JOIN LATERAL (
               SELECT * FROM football.product_provider_fixture_observations o
               WHERE o.provider_code=k.provider AND o.provider_match_id=k.match_id
                 AND o.observed_at<=transaction_timestamp()
               ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1) o""",
        ([item["provider"] for item in native], [item["name"] for item in native]),
    ).fetchall()
    observed = {(provider, match): rest for provider, match, *rest in rows}
    for item in native:
        found = observed.get((item["provider"], item["name"]))
        if found and found[0] and found[1]:
            item["name"] = f"{found[0]} vs {found[1]}"
            item["competition"] = found[2]
            item["kickoff_at"] = found[3].isoformat() if found[3] else None


def history_detail(connection: Connection[Any]) -> str:
    review = (
        """WHEN 'resolution_review_events' THEN (SELECT to_jsonb(e)
        FROM football.resolution_review_events e WHERE e.event_id=p.event_id::uuid)"""
        if review_ready(connection)
        else ""
    )
    if result_review_ready(connection):
        review += """
    WHEN 'product_result_review_revisions' THEN (SELECT to_jsonb(r)
        FROM football.product_result_review_revisions r WHERE r.revision_id=p.event_id::uuid)"""
    if dispositions_ready(connection):
        review += """
    WHEN 'resolution_case_dispositions' THEN (SELECT to_jsonb(d)
        FROM football.resolution_case_dispositions d WHERE d.disposition_id=p.event_id::uuid)"""
    return HISTORY_DETAIL.replace("{review_detail}", review)


def case_groups_cte(view: str) -> str:
    """Root-cause groups over the same filtered cases, at most 101 rows."""
    if view == "history":
        # History is a timeline; grouping 3.7M audit rows cost a full extra scan.
        return """, groups AS (SELECT NULL::text AS provider, 0::bigint AS ord WHERE false)"""
    if view != "identity":
        return """, groups AS (
            SELECT provider,kind,status,reason,NULL::text AS country,count(*) AS count,
                   row_number() OVER (ORDER BY count(*) DESC,provider,kind,status,reason) AS ord
            FROM filtered GROUP BY provider,kind,status,reason
            ORDER BY ord LIMIT 101)"""
    # One fixture scan yields every team and competition scope (three scans before).
    return """, scopes AS (
            SELECT DISTINCT s.kind,s.canonical_id,f.competition_id,m.season_id
            FROM football.product_fixtures f JOIN football.matches m ON m.id=f.fixture_id
            CROSS JOIN LATERAL (VALUES ('team',f.home_team_id),('team',f.away_team_id),
                                       ('competition',f.competition_id)) s(kind,canonical_id)
        ), groups AS (
            SELECT f.provider,f.kind,f.status,f.reason,f.country,s.competition_id,s.season_id,
                   count(*) AS count,
                   row_number() OVER (ORDER BY count(*) DESC,f.provider,f.kind,f.status,f.reason,
                       f.country,s.competition_id,s.season_id) AS ord
            FROM filtered f LEFT JOIN scopes s ON s.kind=f.kind AND s.canonical_id=f.canonical_id
            GROUP BY f.provider,f.kind,f.status,f.reason,f.country,s.competition_id,s.season_id
            ORDER BY ord LIMIT 101)"""


def alignment_detail(connection: Connection[Any], key: str) -> dict[str, Any]:
    """A provider competition's latest schedule-corroboration outcome (#505)."""
    parts = key.split(":", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        raise invalid_request("case key does not name a provider competition")
    row = connection.execute(
        """SELECT to_jsonb(a),c.name,c.country,(
                   SELECT count(*) FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code=a.provider_code
                     AND o.provider_competition_id=a.provider_competition_id
                     AND o.canonical_fixture_id IS NULL)
           FROM football.product_provider_competition_alignments a
           LEFT JOIN football.product_competitions c ON c.competition_id=a.candidate_competition_id
           WHERE a.provider_code=%s AND a.provider_competition_id=%s""",
        (parts[1], parts[2]),
    ).fetchone()
    if row is None:
        raise case_not_found("provider competition alignment not found")
    record = dict(row[0])
    return {
        "case_key": key,
        "kind": "provider_competition",
        "status": "CONTRADICTORY"
        if record["status"] == "CONFLICTING"
        else ("VERIFIED" if record["status"] == "ALIGNED" else "UNRESOLVED"),
        "reason": record["reason"],
        "provider": record["provider_code"],
        "provider_competition_id": record["provider_competition_id"],
        "name": record.get("provider_competition_name"),
        "candidate_competition": None
        if record.get("candidate_competition_id") is None
        else {
            "competition_id": record["candidate_competition_id"],
            "name": row[1],
            "country": row[2],
        },
        "unbound_observations": int(row[3]),
        "evidence": record.get("evidence") or {},
        "first_checked_at": record.get("first_checked_at"),
        "checked_at": record.get("checked_at"),
    }


def fixture_discovery_detail(connection: Connection[Any], key: str) -> dict[str, Any]:
    if not fixture_discovery_ready(connection):
        raise case_not_found("Soccerway fixture discovery attempt not found")
    row = connection.execute(
        """SELECT to_jsonb(d),EXISTS (
                   SELECT 1 FROM football.match_provider_mappings m
                   JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
                   WHERE m.match_id=d.fixture_id AND m.valid_to IS NULL AND m.mapping_confidence=1)
           FROM football.product_soccerway_fixture_discovery d
           WHERE d.fixture_id=%s AND d.last_attempt_at<=transaction_timestamp()""",
        (UUID(key.split(":", 1)[1]),),
    ).fetchone()
    if row is None:
        raise case_not_found("Soccerway fixture discovery attempt not found")
    record, mapped = row
    return {
        "case_key": key,
        "provider": "soccerway",
        "status": "RESOLVED"
        if mapped
        else (
            {
                "AMBIGUOUS_NATIVE_IDS": "REVIEW_REQUIRED",
                "CANONICAL_HISTORY_COLLISION": "BLOCKED",
            }.get(record["reason"], "NEEDS_REVIEW")
        ),
        **record,
    }


def fixture_detail(connection: Connection[Any], key: str) -> dict[str, Any]:
    _, provider, identifier = key.split(":", 2)
    row = connection.execute(
        """SELECT to_jsonb(d) FROM football.product_provider_mapping_decisions d
           WHERE provider_code=%s AND provider_match_id=%s AND created_at<=transaction_timestamp()
           ORDER BY observed_at DESC,decision_id DESC LIMIT 1""",
        (provider, identifier),
    ).fetchone()
    if row is None:
        raise case_not_found("fixture identity case not found")
    state = (
        connection.execute(
            """SELECT s.state,to_jsonb(d) FROM football.native_identity_states s
               JOIN football.product_provider_mapping_decisions d
                 ON d.decision_id=s.effective_decision_id
               WHERE s.provider_code=%s AND s.provider_match_id=%s""",
            (provider, identifier),
        ).fetchone()
        if native_state_ready(connection)
        else None
    )
    observation = connection.execute(
        """SELECT to_jsonb(o) FROM football.product_provider_fixture_observations o
           WHERE provider_code=%s AND provider_match_id=%s AND observed_at<=transaction_timestamp()
           ORDER BY observed_at DESC,observation_id DESC LIMIT 1""",
        (provider, identifier),
    ).fetchone()
    # The effective decision governs (V3 R08_ID); the latest one is kept for context.
    effective = state[1] if state else row[0]
    status = "RESOLVED" if state and state[0] == "RECONCILED" else effective["disposition"]
    return {
        "case_key": key,
        "status": status,
        "identity_state": state[0] if state else None,
        "decision": effective,
        "latest_decision": row[0],
        "observation": observation[0] if observation else None,
        "proposed_action": "Review native IDs and fixture context before choosing a target.",
    }


def _team_merges_ready(connection: Connection[Any]) -> bool:
    """Same-match clusters read effective teams, which need the team-merge schema."""
    row = connection.execute(
        "SELECT to_regclass('football.product_team_merge_decisions') IS NOT NULL"
    ).fetchone()
    return bool(row and row[0])


def fixture_record_detail(connection: Connection[Any], key: str) -> dict[str, Any]:
    identifier = UUID(key.split(":", 1)[1])
    fixture = connection.execute(
        """SELECT to_jsonb(f),r.resolution_status FROM football.product_fixtures f
           LEFT JOIN football.fixture_identity_resolutions r
               ON r.member_fixture_id=f.fixture_id AND r.active
           WHERE f.fixture_id=%s""",
        (identifier,),
    ).fetchone()
    if fixture is None:
        raise case_not_found("fixture record not found")
    sources = connection.execute(
        """SELECT to_jsonb(m)||jsonb_build_object('provider',p.code)
           FROM football.match_provider_mappings m JOIN football.providers p ON p.id=m.provider_id
           WHERE m.match_id=%s ORDER BY m.id""",
        (identifier,),
    ).fetchall()
    resolutions = connection.execute(
        """SELECT to_jsonb(r) FROM football.fixture_identity_resolutions r
           WHERE member_fixture_id=%s ORDER BY created_at,resolution_version""",
        (identifier,),
    ).fetchall()
    dependencies = connection.execute(
        """SELECT count(*) FROM football.product_forecasts WHERE fixture_id=%s""", (identifier,)
    ).fetchone()
    return {
        "case_key": key,
        "status": "BLOCKED"
        if fixture[1] in {"AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"}
        else fixture[0]["identity_status"],
        "fixture": fixture[0],
        "source_mappings": [row[0] for row in sources],
        "resolutions": [row[0] for row in resolutions],
        "published_forecasts": dependencies[0] if dependencies else 0,
        "same_event": same_event_case(connection, identifier)
        if _team_merges_ready(connection)
        else None,
        "proposed_action": "Review teams, competition, season and source before merging.",
    }


def case_detail(
    connection: Connection[Any],
    root: Path,
    key: str,
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    kind = key.split(":", 1)[0]
    if kind in {
        "team",
        "competition",
        "fixture_record",
        "fixture_discovery",
        "resource",
        "dataset",
        "result_review",
    }:
        try:
            UUID(key.split(":", 1)[1])
        except (IndexError, ValueError) as error:
            raise invalid_request("case key does not name a recorded identifier") from error
    readers = {
        "provider_competition": alignment_detail,
        "fixture": fixture_detail,
        "fixture_discovery": fixture_discovery_detail,
        "fixture_record": fixture_record_detail,
        "external_prediction": external_detail,
        "result_review": result_review_detail,
    }
    if kind in {"team", "competition"}:
        result = mapping_detail(
            connection,
            root,
            cast(Literal["team", "competition"], kind),
            UUID(key.split(":", 1)[1]),
            verifier,
        )
    elif kind in readers:
        result = readers[kind](connection, key)
    elif kind in {"resource", "dataset"}:
        result = data_detail(connection, root, key)
    elif kind in {"stage", "parity"}:
        from football.product.resolution_migration import migration_detail

        result = migration_detail(connection, Path.cwd(), key)
    else:
        raise invalid_request("unsupported resolution case")
    result["recovery_work"] = recovery_work(connection, key)
    result["parity_work"] = parity_work(connection, key)
    if kind in {"resource", "dataset"}:
        result["file_recovery_work"] = file_recovery_work(connection, key)
    result["downstream_work"] = downstream_progress(connection, key)
    result.pop("evidence_version", None)
    review = latest_review(connection, key)
    result["latest_review"] = {k: v for k, v in review.items() if k != "detail"} if review else None
    evidence = external_case_evidence(result) if kind == "external_prediction" else result
    result["evidence_version"] = sha256_json(evidence)
    # Derived from the evidence above; it is guidance, not evidence, so it is not hashed.
    result["guidance"] = case_guidance(kind, result)
    return result


def latest_review(connection: Connection[Any], key: str) -> dict[str, Any] | None:
    if not review_ready(connection):
        return None
    row = connection.execute(
        """SELECT to_jsonb(e) FROM football.resolution_review_events e WHERE case_key=%s
           ORDER BY recorded_at DESC,event_id DESC LIMIT 1""",
        (key,),
    ).fetchone()
    return cast(dict[str, Any], row[0]) if row else None


def parity_work(connection: Connection[Any], key: str) -> list[dict[str, Any]]:
    ready = connection.execute("SELECT to_regclass('football.resolution_parity_work')").fetchone()
    if not ready or not ready[0]:
        return []
    return [
        row[0]
        for row in connection.execute(
            """SELECT jsonb_build_object('work_id',w.work_id,'state',w.state,
        'requested_at',w.requested_at,'finished_at',w.finished_at,
        'error',w.last_error_message,'report_sha256',b.outcome->>'report_sha256',
        'parity_status',b.outcome->'report'->>'status',
        'next_action','Inspect Migration Parity for exact checks and retained discrepancies')
        FROM football.resolution_parity_work b JOIN football.work_items w USING(work_id)
        JOIN football.resolution_review_events e USING(request_id)
        WHERE e.case_key=%s ORDER BY w.requested_at DESC,w.work_id DESC LIMIT 20""",
            (key,),
        )
    ]


def file_recovery_work(connection: Connection[Any], key: str) -> list[dict[str, Any]]:
    ready = connection.execute(
        "SELECT to_regclass('football.resolution_file_recovery_work')"
    ).fetchone()
    if not ready or not ready[0]:
        return []
    return [
        row[0]
        for row in connection.execute(
            """SELECT jsonb_build_object('work_id',w.work_id,'state',w.state,
           'request_id',b.request_id,'attempt_count',w.attempt_count,
           'error_code',w.last_error_code,'error',w.last_error_message,'outcome',b.outcome,
           'plan',b.plan,'total_attempts',count(*) OVER())
           FROM football.resolution_file_recovery_work b JOIN football.work_items w USING(work_id)
           JOIN football.resolution_review_events e ON e.request_id=b.request_id
           WHERE e.case_key=%s ORDER BY w.requested_at DESC,w.work_id DESC LIMIT 100""",
            (key,),
        )
    ]


def append_event(
    connection: Connection[Any],
    request: dict[str, Any],
    actor: str,
    request_hash: str,
    detail: dict[str, Any],
) -> dict[str, Any]:
    row = connection.execute(
        """INSERT INTO football.resolution_review_events
           (request_id,case_key,action,actor,reason,evidence_version,request_sha256,detail)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING to_jsonb(resolution_review_events)""",
        (
            request["request_id"],
            request["case_key"],
            request["action"],
            actor,
            request["reason"],
            request["evidence_version"],
            request_hash,
            Jsonb(detail),
        ),
    ).fetchone()
    assert row is not None
    return cast(dict[str, Any], row[0])


def result_review_ready(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT to_regclass('football.product_result_review_revisions')"
    ).fetchone()
    return bool(row and row[0])


def review_ready(connection: Connection[Any]) -> bool:
    row = connection.execute("SELECT to_regclass('football.resolution_review_events')").fetchone()
    return bool(row and row[0])


def recovery_work(connection: Connection[Any], key: str) -> list[dict[str, Any]]:
    exists = connection.execute(
        "SELECT to_regclass('football.resolution_recovery_work')"
    ).fetchone()
    if not exists or not exists[0]:
        return []
    return [
        row[0]
        for row in connection.execute(
            """SELECT jsonb_build_object('work_id',w.work_id,'state',w.state,
           'request_id',b.request_id,'attempt_count',w.attempt_count,
           'error_code',w.last_error_code,'outcome',b.outcome,'total_pages',count(*) OVER())
           FROM football.resolution_recovery_work b JOIN football.work_items w USING(work_id)
           JOIN football.resolution_review_events e ON e.request_id=b.request_id
           WHERE e.case_key=%s ORDER BY w.requested_at DESC,w.work_id DESC LIMIT 100""",
            (key,),
        )
    ]


def downstream_progress(connection: Connection[Any], key: str) -> dict[str, Any]:
    exists = connection.execute(
        "SELECT to_regclass('football.resolution_recovery_work')"
    ).fetchone()
    if not exists or not exists[0]:
        return {"status": "NOT_REQUESTED"}
    row = connection.execute(
        """WITH latest AS (
            SELECT request_id FROM football.resolution_review_events e WHERE case_key=%s
              AND EXISTS (SELECT 1 FROM football.resolution_recovery_work b
                          WHERE b.request_id=e.request_id)
            ORDER BY recorded_at DESC,event_id DESC LIMIT 1
        ), scopes AS (
            SELECT target_id AS fixture_id FROM football.resolution_recovery_targets
            WHERE request_id IN(SELECT request_id FROM latest) AND target_kind='FIXTURE'
            UNION SELECT (result->>'fixture_id')::uuid FROM football.resolution_recovery_results
            WHERE request_id IN(SELECT request_id FROM latest) AND result->>'fixture_id' IS NOT NULL
        ) SELECT jsonb_build_object(
            'recovery_pending',(SELECT count(*) FROM football.resolution_recovery_work b
                JOIN football.work_items w USING(work_id) WHERE b.request_id=latest.request_id
                AND w.state IN('PENDING','RUNNING','RETRY_WAIT')),
            'recovery_blocked',(SELECT count(*) FROM football.resolution_recovery_work b
                JOIN football.work_items w USING(work_id) WHERE b.request_id=latest.request_id
                AND w.state IN('BLOCKED','FAILED','CANCELLED')),
            'blocked_targets',(SELECT count(*) FROM football.resolution_recovery_results
                WHERE request_id=latest.request_id AND result->>'status'='BLOCKED'),
            'forecast_pending',(SELECT count(*) FROM football.product_forecast_refresh_work
                WHERE fixture_id IN(SELECT fixture_id FROM scopes)
                  AND generation>completed_generation),
            'context_pending',(SELECT count(*) FROM football.product_context_report_refresh_work
                WHERE fixture_id IN(SELECT fixture_id FROM scopes)
                  AND generation>completed_generation),
            'report_pending',(SELECT count(*) FROM football.product_report_refresh_work
                WHERE generation>completed_generation AND
                  ((report_kind='PERFORMANCE' AND scope_id IN(SELECT competition_id
                    FROM football.product_fixtures
                    WHERE fixture_id IN(SELECT fixture_id FROM scopes)))
                  OR (report_kind='COMPARISON' AND scope_id IN(SELECT prediction_id
                    FROM football.external_prediction_effective
                    WHERE effective_fixture_id IN(SELECT fixture_id FROM scopes))))),
            'external_pending',(SELECT count(*) FROM football.external_prediction_refresh_work
                WHERE generation>completed_generation AND prediction_id IN(SELECT prediction_id
                    FROM football.external_prediction_effective
                    WHERE effective_fixture_id IN(SELECT fixture_id FROM scopes)))
        ) FROM latest""",
        (key,),
    ).fetchone()
    if row is None:
        return {"status": "NOT_REQUESTED"}
    result = cast(dict[str, Any], row[0])
    result["status"] = (
        "BLOCKED"
        if result["blocked_targets"] or result["recovery_blocked"]
        else (
            "PENDING"
            if any(
                result[name]
                for name in (
                    "recovery_pending",
                    "forecast_pending",
                    "context_pending",
                    "report_pending",
                    "external_pending",
                )
            )
            else "NO_PENDING_WORK_IN_AFFECTED_SCOPES"
        )
    )
    result["scope"] = "Latest recovery request; shared generations may include later requests"
    return result
