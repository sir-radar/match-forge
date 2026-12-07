"""Arrival-order-independent provider mapping convergence (#931).

One real-world fixture has one canonical identity and may carry one active native
of every qualified provider. A provider that lists a match before any canonical
fixture exists records why it cannot bind (no candidate, season unknown) and keeps
the observation. When another provider later admits the fixture, nothing used to
look at that held observation again, so the first provider never mapped.

This pass proposes those natives and replays their newest retained observation
through the provider's own resolver, which alone decides and records the outcome.
A proposal needs the provider's trusted competition crosswalk and both trusted team
crosswalks to name exactly one verified fixture within the resolver's kickoff
tolerance that has no active native of this provider. Contradicted natives stay
for review; suspended providers are skipped. Nothing is requested from a provider.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from psycopg import Error

from football.product.provider_admission import provider_permission

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync

CONVERGENCE_VERSION = "ProviderMappingConvergenceV1"
CONVERGENCE_LIMIT = 200
CONVERGENCE_BUDGET = timedelta(seconds=60)
CONVERGENCE_LOOKBACK = timedelta(days=120)
CONVERGENCE_LOOKAHEAD = timedelta(days=14)

# A native is due when it was never decided, or when its fixture, the fixture's
# other mappings, or this provider's identity admissions changed after its last
# decision. A refusal therefore is not replayed again until something changes.
_PROPOSALS = """
WITH provider AS (SELECT id FROM football.providers WHERE code=%(provider)s),
evidence AS MATERIALIZED (
    SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id,o.provider_competition_id,
           o.provider_competition_name,o.provider_home_team_id,o.provider_away_team_id,
           o.kickoff_at
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code=%(provider)s
      AND o.kickoff_at>=statement_timestamp()-%(lookback)s
      AND o.kickoff_at<statement_timestamp()+%(lookahead)s
      AND o.provider_home_team_id IS NOT NULL AND o.provider_away_team_id IS NOT NULL
    ORDER BY o.provider_match_id,o.observed_at DESC,o.observation_id DESC
), open AS MATERIALIZED (
    SELECT e.* FROM evidence e
    WHERE NOT EXISTS (
            SELECT 1 FROM football.match_provider_mappings m JOIN provider p ON p.id=m.provider_id
            WHERE m.provider_match_id=e.provider_match_id AND m.valid_to IS NULL)
      AND NOT EXISTS (
            SELECT 1 FROM football.native_identity_states s
            WHERE s.provider_code=%(provider)s AND s.provider_match_id=e.provider_match_id
              AND s.state IN ('CONTRADICTED','ACCEPTED'))
), trusted_competitions AS MATERIALIZED (
    SELECT m.provider_competition_id,m.provider_competition_scope,m.competition_id
    FROM football.competition_provider_mappings m JOIN provider p ON p.id=m.provider_id
    WHERE m.valid_to IS NULL AND m.mapping_confidence=1
      AND m.provider_competition_id IN (SELECT provider_competition_id FROM open)
      AND football.product_mapping_trusted('competition',m.id,m.competition_id)
), trusted_teams AS MATERIALIZED (
    SELECT m.provider_team_id,
           football.product_team_merge_at(m.effective_team_id,statement_timestamp()) AS team
    FROM football.product_effective_team_mappings m JOIN provider p ON p.id=m.provider_id
    WHERE m.valid_to IS NULL
      AND m.provider_team_id IN (
          SELECT provider_home_team_id FROM open UNION SELECT provider_away_team_id FROM open)
      AND football.product_mapping_trusted('team',m.id,m.effective_team_id)
), matched AS MATERIALIZED (
    SELECT DISTINCT o.provider_match_id,o.kickoff_at,f.fixture_id,f.updated_at
    FROM open o
    JOIN trusted_competitions c ON c.provider_competition_id=o.provider_competition_id
     -- ASCII approximation of competition_scope(); the resolver applies the exact scope.
     AND c.provider_competition_scope IN ('', trim(regexp_replace(
         lower(COALESCE(o.provider_competition_name,'')),'[^a-z0-9]+',' ','g')))
    JOIN trusted_teams h ON h.provider_team_id=o.provider_home_team_id
    JOIN trusted_teams a ON a.provider_team_id=o.provider_away_team_id
    JOIN football.product_fixtures f ON f.competition_id=c.competition_id
     AND f.kickoff_at BETWEEN o.kickoff_at-%(tolerance)s AND o.kickoff_at+%(tolerance)s
     AND f.identity_status='VERIFIED'
    WHERE football.product_team_merge_at(f.home_team_id,statement_timestamp())=h.team
      AND football.product_team_merge_at(f.away_team_id,statement_timestamp())=a.team
), single AS (
    SELECT provider_match_id,min(kickoff_at) AS kickoff_at,
           (array_agg(fixture_id))[1] AS fixture_id,max(updated_at) AS updated_at
    FROM matched GROUP BY 1 HAVING count(DISTINCT fixture_id)=1
)
SELECT s.provider_match_id,s.fixture_id,count(*) OVER ()
FROM single s
LEFT JOIN LATERAL (
    SELECT max(d.created_at) AS at FROM football.product_provider_mapping_decisions d
    WHERE d.provider_code=%(provider)s AND d.provider_match_id=s.provider_match_id) d ON true
WHERE NOT EXISTS (
        SELECT 1 FROM football.match_provider_mappings m JOIN provider p ON p.id=m.provider_id
        WHERE m.match_id=s.fixture_id AND m.valid_to IS NULL)
  AND (d.at IS NULL OR d.at<s.updated_at
       OR d.at<(SELECT max(m.created_at) FROM football.match_provider_mappings m
                WHERE m.match_id=s.fixture_id AND m.valid_to IS NULL)
       OR d.at<(SELECT max(a.decided_at) FROM football.product_identity_admissions a
                WHERE a.provider_code=%(provider)s))
ORDER BY s.kickoff_at DESC,s.provider_match_id
LIMIT %(limit)s
"""

# The newest retained observation of each proposed native, in the column order
# reconcile_retained_observation expects.
_SOURCES = """
SELECT DISTINCT ON (o.provider_match_id)
    o.provider_match_id,o.provider_competition_id,o.provider_home_team_id,
    o.provider_away_team_id,o.provider_home_team_name,o.provider_away_team_name,
    o.kickoff_at,o.canonical_status,o.provider_status,o.home_score,o.away_score,
    o.match_minute,o.added_time,o.period,o.source_updated_at,o.observed_at,
    o.provider_competition_name,o.source_snapshot_id,o.result_score_basis
FROM football.product_provider_fixture_observations o
JOIN football.source_snapshots snapshot
  ON snapshot.id=o.source_snapshot_id AND snapshot.status='validated'
WHERE o.provider_code=%s AND o.provider_match_id=ANY(%s)
  AND o.provider_home_team_name IS NOT NULL AND o.provider_away_team_name IS NOT NULL
ORDER BY o.provider_match_id,o.observed_at DESC,o.observation_id DESC
"""


def converge_provider_mappings(
    sync: OperationalProviderSync,
    *,
    limit: int = CONVERGENCE_LIMIT,
    budget: timedelta = CONVERGENCE_BUDGET,
    lookback: timedelta = CONVERGENCE_LOOKBACK,
) -> dict[str, Any]:
    """Bind this provider's held natives to fixtures other providers admitted since."""
    provider = sync.provider_code
    permission = provider_permission(sync.connection, provider, "CANONICAL")
    sync.connection.commit()
    if not permission.allows("FULL"):
        return {"version": CONVERGENCE_VERSION, "skipped": f"CANONICAL_{permission.level}"}
    deadline = datetime.now(UTC) + budget
    proposals = sync.connection.execute(
        _PROPOSALS,
        {
            "provider": provider,
            "lookback": lookback,
            "lookahead": CONVERGENCE_LOOKAHEAD,
            "tolerance": sync.kickoff_tolerance,
            "limit": limit,
        },
    ).fetchall()
    proposed = {str(row[0]): row[1] for row in proposals}
    sources = (
        sync.connection.execute(_SOURCES, (provider, sorted(proposed))).fetchall()
        if proposed
        else []
    )
    sync.connection.commit()
    bound = declined = 0
    reasons: dict[str, int] = {}
    for source in sources:
        if datetime.now(UTC) >= deadline:
            break
        try:
            with sync.connection.transaction():
                fixture = sync.reconcile_retained_observation(source)
        except (Error, ValueError) as error:
            fixture = None
            reason = "BLOCKED: " + ((str(error).splitlines() or [""])[0])[:120]
        else:
            reason = "BOUND_ELSEWHERE" if fixture is not None else "RESOLVER_DECLINED"
        if fixture is not None and fixture == proposed[str(source[0])]:
            bound += 1
            continue
        declined += 1
        reasons[reason] = reasons.get(reason, 0) + 1
    return {
        "version": CONVERGENCE_VERSION,
        "due": int(proposals[0][2]) if proposals else 0,
        "proposed": len(proposed),
        "bound": bound,
        "declined": declined,
        "declined_reasons": dict(sorted(reasons.items())),
    }
