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
from pathlib import Path
from typing import TYPE_CHECKING, Any

from psycopg import Connection, Error

from football.product.provider_admission import provider_permission

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync

CONVERGENCE_VERSION = "ProviderMappingConvergenceV1"
CONVERGENCE_LIMIT = 200
CONVERGENCE_BUDGET = timedelta(seconds=60)
CONVERGENCE_LOOKAHEAD = timedelta(days=365)

CONVERGENCE_LOCK = "football.provider_mapping_convergence"
RETRY_BASE = timedelta(minutes=10)
RETRY_CAP = timedelta(days=1)
MAX_CONVERGENCE_ATTEMPTS = 8

# A native is due when it was never attempted, or when its fixture, the fixture's
# other mappings or an identity change followed its last attempt, and its retry
# backoff has passed. Attempts are recorded per native in the existing provider
# refresh state, so a pass resumes where the last one stopped over the whole
# history, and a refusal is not replayed until something changes.
_PROPOSALS = """
WITH provider AS (SELECT id FROM football.providers WHERE code=%(provider)s),
changed AS (
    -- Identity changes that can make a refused native resolvable: crosswalk
    -- admission or alignment, team merges, competition redirects and this
    -- provider's own trust decisions (a reactivation after a suspension).
    SELECT greatest(
        (SELECT max(decided_at) FROM football.product_identity_admissions
         WHERE provider_code=%(provider)s),
        (SELECT max(decided_at) FROM football.product_team_merge_decisions),
        (SELECT max(greatest(decided_at,reversed_at))
         FROM football.competition_identity_redirects),
        (SELECT max(decided_at) FROM football.provider_admission_decisions
         WHERE provider_code=%(provider)s),
        (SELECT max(created_at) FROM football.team_provider_mappings
         WHERE valid_to IS NULL),
        (SELECT max(checked_at) FROM football.product_provider_competition_alignments
         WHERE provider_code=%(provider)s),
        (SELECT max(recorded_at) FROM football.canonical_competition_aliases
         WHERE provider_code IS NULL OR provider_code=%(provider)s),
        (SELECT max(updated_at) FROM football.product_provider_discovery_knowledge
         WHERE provider_code=%(provider)s AND status='ACTIVE')) AS at
),
evidence AS MATERIALIZED (
    SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id,o.provider_competition_id,
           o.provider_competition_name,o.provider_home_team_id,o.provider_away_team_id,
           o.kickoff_at
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code=%(provider)s
      AND (%(lookback)s::interval IS NULL OR o.kickoff_at>=statement_timestamp()-%(lookback)s)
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
LEFT JOIN football.product_provider_refresh_state d
  ON d.provider_code=%(provider)s AND d.resource_name='convergence:'||s.provider_match_id
WHERE NOT EXISTS (
        SELECT 1 FROM football.match_provider_mappings m JOIN provider p ON p.id=m.provider_id
        WHERE m.match_id=s.fixture_id AND m.valid_to IS NULL)
  AND (d.provider_code IS NULL OR (d.next_attempt_at<=statement_timestamp() AND (
       d.last_attempt_at<s.updated_at
       OR d.last_attempt_at<(SELECT max(m.created_at) FROM football.match_provider_mappings m
                WHERE m.match_id=s.fixture_id AND m.valid_to IS NULL)
       OR d.last_attempt_at<(SELECT at FROM changed))))
-- Never-attempted natives first, then the longest-waiting refusal: every due native
-- is reached within a bounded number of passes, so no backlog starves.
ORDER BY d.last_attempt_at ASC NULLS FIRST,s.kickoff_at DESC,s.provider_match_id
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


def _classify_error(error: BaseException) -> str:
    if isinstance(error, FileNotFoundError):
        return "MISSING_SNAPSHOT"
    if isinstance(error, OSError):
        return "STORAGE_IO_ERROR"
    if isinstance(error, Error):
        return "TRANSIENT_DB"
    if isinstance(error, ValueError):
        return "VALIDATION_ERROR"
    return "RUNTIME_ERROR"


def convergence_failure_summary(
    connection: Connection[Any], *, provider_code: str | None = None
) -> list[dict[str, Any]]:
    """Return actionable convergence and held-replay failures for operator/recovery visibility."""
    rows = connection.execute(
        """SELECT provider_code, resource_name, failed_requests,
                  last_attempt_at, next_attempt_at, last_error
           FROM football.product_provider_refresh_state
           WHERE failed_requests > 0
             AND (resource_name LIKE 'convergence-run:%%'
                  OR resource_name LIKE 'convergence:%%'
                  OR resource_name LIKE 'held-replay:%%')
             AND (%s::text IS NULL OR provider_code = %s)
           ORDER BY last_attempt_at DESC NULLS LAST, provider_code, resource_name
           LIMIT 200""",
        (provider_code, provider_code),
    ).fetchall()
    return [
        {
            "provider_code": str(r[0]),
            "resource_name": str(r[1]),
            "failed_requests": int(r[2]),
            "last_attempt_at": r[3].isoformat() if r[3] else None,
            "next_attempt_at": r[4].isoformat() if r[4] else None,
            "last_error": r[5],
        }
        for r in rows
    ]


def converge_all_providers(
    connection: Connection[Any],
    data_root: Path,
    *,
    limit: int = CONVERGENCE_LIMIT,
    budget: timedelta = CONVERGENCE_BUDGET,
) -> dict[str, Any]:
    """Converge every provider that retains fixture observations, one pass at a time.

    A provider adapter that retains observations is included without registration.
    A concurrent pass (another lane) skips instead of repeating the same work.
    """
    from football.product.operational_provider_sync import OperationalProviderSync

    lock = connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (CONVERGENCE_LOCK,)
    ).fetchone()
    connection.commit()
    if lock is None or not lock[0]:
        return {"version": CONVERGENCE_VERSION, "skipped": "CONCURRENT_PASS"}
    try:
        providers_rows = connection.execute(
            """SELECT p.code, r.last_attempt_at
               FROM football.providers p
               LEFT JOIN football.product_provider_refresh_state r
                 ON r.provider_code = p.code
                AND r.resource_name = 'convergence-run:' || p.code
               WHERE EXISTS (
                   SELECT 1 FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code = p.code
               )
               ORDER BY (p.code = 'soccerway') DESC, r.last_attempt_at ASC NULLS FIRST, p.code"""
        ).fetchall()
        connection.commit()
        result: dict[str, Any] = {"version": CONVERGENCE_VERSION, "providers": {}}
        active_providers: list[str] = []
        for row in providers_rows:
            code = str(row[0])
            permission = provider_permission(connection, code, "CANONICAL")
            connection.commit()
            if not permission.allows("FULL"):
                result["providers"][code] = {"skipped": f"CANONICAL_{permission.level}"}
                continue
            active_providers.append(code)
        deadline = datetime.now(UTC) + budget
        for idx, code in enumerate(active_providers):
            remaining = deadline - datetime.now(UTC)
            if remaining <= timedelta(0):
                result["providers"][code] = {"skipped": "BUDGET"}
                continue
            rem_count = len(active_providers) - idx
            if code == "soccerway" and rem_count > 1:
                slice_budget = max(remaining * 0.4, remaining / rem_count)
            else:
                slice_budget = remaining / rem_count
            sync = OperationalProviderSync(connection, data_root, provider_code=code)
            try:
                provider_result = converge_provider_mappings(sync, limit=limit, budget=slice_budget)
                provider_result["budget_allocated_seconds"] = round(slice_budget.total_seconds(), 3)
                result["providers"][code] = provider_result
                _record_attempt(sync, code, None, prefix="convergence-run:")
            except (Error, OSError, ValueError, RuntimeError) as error:
                # One provider's failure (including missing snapshot) never stops the others,
                # and is durably recorded with classification and backoff for retry discovery.
                connection.rollback()
                kind = _classify_error(error)
                err_msg = f"[{kind}] {type(error).__name__}: {error}"[:300]
                try:
                    _record_attempt(sync, code, err_msg, prefix="convergence-run:")
                except (Error, OSError):
                    connection.rollback()
                result["providers"][code] = {
                    "error": err_msg,
                    "classification": kind,
                    "budget_allocated_seconds": round(slice_budget.total_seconds(), 3),
                }
        return result
    finally:
        connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (CONVERGENCE_LOCK,))
        connection.commit()


def converge_provider_mappings(
    sync: OperationalProviderSync,
    *,
    limit: int = CONVERGENCE_LIMIT,
    budget: timedelta = CONVERGENCE_BUDGET,
    lookback: timedelta | None = None,
) -> dict[str, Any]:
    """Bind this provider's held natives to fixtures other providers admitted since."""
    provider = sync.provider_code
    permission = provider_permission(sync.connection, provider, "CANONICAL")
    sync.connection.commit()
    if not permission.allows("FULL"):
        return {"version": CONVERGENCE_VERSION, "skipped": f"CANONICAL_{permission.level}"}
    started = datetime.now(UTC)
    deadline = started + budget
    proposal_deadline = started + (budget * 0.6)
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
    rows = (
        sync.connection.execute(_SOURCES, (provider, list(proposed))).fetchall() if proposed else []
    )
    sync.connection.commit()
    by_native = {str(row[0]): row for row in rows}
    sources = [by_native[native] for native in proposed if native in by_native]
    bound = declined = 0
    reasons: dict[str, int] = {}
    for source in sources:
        if datetime.now(UTC) >= proposal_deadline:
            break
        native = str(source[0])
        try:
            with sync.connection.transaction():
                fixture = sync.reconcile_retained_observation(source)
        except (Error, ValueError, OSError) as error:
            fixture = None
            kind = _classify_error(error)
            reason = f"[{kind}] " + ((str(error).splitlines() or [""])[0])[:120]
        else:
            reason = "BOUND_ELSEWHERE" if fixture is not None else "RESOLVER_DECLINED"
        success = fixture is not None and fixture == proposed[native]
        _record_attempt(sync, native, None if success else reason)
        if success:
            bound += 1
            continue
        declined += 1
        reasons[reason] = reasons.get(reason, 0) + 1
    from football.product.schedule_corroboration import settle_native_collisions

    collisions = (
        settle_native_collisions(sync, limit=limit)
        if datetime.now(UTC) < deadline
        else {"skipped": "BUDGET"}
    )
    remaining_budget = deadline - datetime.now(UTC)
    held_replay = (
        replay_held_observations(sync, limit=limit, budget=remaining_budget)
        if remaining_budget > timedelta(0)
        else {"skipped": "BUDGET"}
    )
    return {
        "version": CONVERGENCE_VERSION,
        "due": int(proposals[0][2]) if proposals else 0,
        "proposed": len(proposed),
        "attempted": bound + declined,
        "bound": bound,
        "declined": declined,
        "declined_reasons": dict(sorted(reasons.items())),
        "held_replay": held_replay,
        "native_collisions": collisions,
        "elapsed_seconds": round((datetime.now(UTC) - started).total_seconds(), 3),
    }


_HELD_REPLAY_CANDIDATES = """
WITH changed AS (
    SELECT greatest(
        (SELECT max(decided_at) FROM football.product_identity_admissions
         WHERE provider_code=%(provider)s),
        (SELECT max(decided_at) FROM football.product_team_merge_decisions),
        (SELECT max(greatest(decided_at,reversed_at))
         FROM football.competition_identity_redirects),
        (SELECT max(decided_at) FROM football.provider_admission_decisions
         WHERE provider_code=%(provider)s),
        (SELECT max(created_at) FROM football.team_provider_mappings
         WHERE valid_to IS NULL),
        (SELECT max(checked_at) FROM football.product_provider_competition_alignments
         WHERE provider_code=%(provider)s),
        (SELECT max(recorded_at) FROM football.canonical_competition_aliases
         WHERE provider_code IS NULL OR provider_code=%(provider)s),
        (SELECT max(updated_at) FROM football.product_provider_discovery_knowledge
         WHERE provider_code=%(provider)s AND status='ACTIVE')) AS at
),
latest AS MATERIALIZED (
    SELECT DISTINCT ON (o.provider_match_id)
        o.provider_match_id, o.kickoff_at, o.canonical_status,
        o.provider_competition_id, o.observed_at,
        o.provider_home_team_name, o.provider_away_team_name
    FROM football.product_provider_fixture_observations o
    JOIN football.source_snapshots s
      ON s.id = o.source_snapshot_id AND s.status = 'validated'
    WHERE o.provider_code = %(provider)s
      AND o.canonical_fixture_id IS NULL
      AND o.provider_home_team_name IS NOT NULL
      AND o.provider_away_team_name IS NOT NULL
    ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC
),
-- Days with an external prediction still waiting for a fixture.
unmatched_days AS MATERIALIZED (
    SELECT DISTINCT prediction_date FROM football.external_prediction_effective
    WHERE effective_fixture_id IS NULL
),
eligible AS (
    SELECT l.*,
        CASE
            WHEN l.canonical_status IN ('LIVE', 'HALF_TIME', 'INTERRUPTED') THEN 1
            WHEN (l.kickoff_at AT TIME ZONE 'UTC')::date = CURRENT_DATE THEN 2
            WHEN (l.kickoff_at AT TIME ZONE 'UTC')::date > CURRENT_DATE THEN 3
            WHEN (l.kickoff_at AT TIME ZONE 'UTC')::date
                 IN (SELECT prediction_date FROM unmatched_days) THEN 4
            WHEN l.kickoff_at >= CURRENT_DATE - interval '30 days' THEN 5
            ELSE 6
        END AS priority_tier
    FROM latest l
    LEFT JOIN football.product_provider_refresh_state r
      ON r.provider_code = %(provider)s
     AND r.resource_name = 'held-replay:' || l.provider_match_id
    WHERE NOT EXISTS (
            SELECT 1 FROM football.match_provider_mappings m
            JOIN football.providers p ON p.id = m.provider_id AND p.code = %(provider)s
            WHERE m.provider_match_id = l.provider_match_id AND m.valid_to IS NULL
        )
      AND NOT EXISTS (
            SELECT 1 FROM football.native_identity_states s
            WHERE s.provider_code = %(provider)s AND s.provider_match_id = l.provider_match_id
              AND s.state IN ('CONTRADICTED', 'ACCEPTED')
        )
      AND NOT EXISTS (
            SELECT 1 FROM football.product_provider_refresh_state c
            WHERE c.provider_code = %(provider)s
              AND c.resource_name = 'convergence:' || l.provider_match_id
              AND c.failed_requests > 0
              AND c.last_attempt_at >= COALESCE((SELECT at FROM changed), '-infinity'::timestamptz)
              AND NOT EXISTS (
                  SELECT 1 FROM football.product_fixtures f
                  WHERE f.identity_status = 'VERIFIED'
                    AND f.updated_at > c.last_attempt_at
              )
        )
      AND (
          r.provider_code IS NULL
          OR r.next_attempt_at <= statement_timestamp()
          OR r.last_attempt_at < (SELECT at FROM changed)
      )
)
SELECT e.provider_match_id, e.priority_tier, count(*) OVER ()
FROM eligible e
LEFT JOIN football.product_provider_refresh_state r
  ON r.provider_code = %(provider)s
 AND r.resource_name = 'held-replay:' || e.provider_match_id
ORDER BY r.last_attempt_at ASC NULLS FIRST,
         e.priority_tier ASC, e.kickoff_at DESC, e.provider_match_id
LIMIT %(limit)s
"""


def replay_held_observations(
    sync: OperationalProviderSync,
    *,
    limit: int = CONVERGENCE_LIMIT,
    budget: timedelta = CONVERGENCE_BUDGET,
) -> dict[str, Any]:
    """Replay held or undecided retained observations in priority order without HTTP requests."""
    started = datetime.now(UTC)
    deadline = started + budget
    candidates = sync.connection.execute(
        _HELD_REPLAY_CANDIDATES,
        {"provider": sync.provider_code, "limit": limit},
    ).fetchall()
    natives = [str(row[0]) for row in candidates]
    rows = (
        sync.connection.execute(_SOURCES, (sync.provider_code, natives)).fetchall()
        if natives
        else []
    )
    sync.connection.commit()
    by_native = {str(row[0]): row for row in rows}
    ordered_sources = [by_native[n] for n in natives if n in by_native]
    bound = held = 0
    previous_inference = sync.season_calendar_inference
    if sync.provider_code == "soccerway":
        sync.season_calendar_inference = True
    try:
        for source in ordered_sources:
            if datetime.now(UTC) >= deadline:
                break
            native = str(source[0])
            try:
                with sync.connection.transaction():
                    fixture = sync.reconcile_retained_observation(source)
            except (Error, ValueError, OSError) as error:
                fixture = None
                kind = _classify_error(error)
                reason: str | None = f"[{kind}] " + ((str(error).splitlines() or [""])[0])[:120]
            else:
                reason = None if fixture is not None else "HELD"
            _record_attempt(sync, native, reason, prefix="held-replay:")
            if fixture is not None:
                bound += 1
            else:
                held += 1
    finally:
        sync.season_calendar_inference = previous_inference
    exhausted_row = sync.connection.execute(
        """SELECT count(*)
           FROM football.product_provider_refresh_state
           WHERE provider_code = %s
             AND resource_name LIKE 'held-replay:%%'
             AND failed_requests >= %s
             AND next_attempt_at > statement_timestamp()""",
        (sync.provider_code, MAX_CONVERGENCE_ATTEMPTS),
    ).fetchone()
    exhausted_count = int(exhausted_row[0] or 0) if exhausted_row else 0
    return {
        "due": int(candidates[0][2]) if candidates else 0,
        "attempted": bound + held,
        "bound": bound,
        "held": held,
        "exhausted_count": exhausted_count,
    }


def _record_attempt(
    sync: OperationalProviderSync, native: str, error: str | None, *, prefix: str = "convergence:"
) -> None:
    """Checkpoint one native's attempt; a refusal backs off until something changes."""
    with sync.connection.transaction():
        sync.connection.execute(
            """INSERT INTO football.product_provider_refresh_state AS s (
                   provider_code,resource_name,last_attempt_at,last_success_at,
                   next_attempt_at,failed_requests,last_error)
               VALUES (%(provider)s,%(prefix)s||%(native)s,clock_timestamp(),
                       CASE WHEN %(error)s::text IS NULL THEN clock_timestamp() END,
                       clock_timestamp()+%(base)s,%(failed)s,%(error)s)
               ON CONFLICT (provider_code,resource_name) DO UPDATE SET
                   last_attempt_at=excluded.last_attempt_at,
                   last_success_at=COALESCE(excluded.last_success_at,s.last_success_at),
                   failed_requests=CASE WHEN %(error)s::text IS NULL THEN 0
                                        ELSE s.failed_requests+1 END,
                   next_attempt_at=clock_timestamp()+least(
                       %(cap)s::interval,
                       %(base)s::interval*power(2,least(s.failed_requests,8))),
                   last_error=excluded.last_error""",
            {
                "provider": sync.provider_code,
                "prefix": prefix,
                "native": native,
                "error": error,
                "failed": 0 if error is None else 1,
                "base": RETRY_BASE,
                "cap": RETRY_CAP,
            },
        )
