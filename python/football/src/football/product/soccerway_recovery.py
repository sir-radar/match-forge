"""Soccerway result recovery through the existing operational owners.

Each run, bounded:

1. Reads the daily listings that are due (the current UTC date and the seven
   before it), newest most often.
2. Reads the complete result pages of a few competitions that hold MatchForge
   fixtures still missing a final: competitions already admitted first, then
   competitions whose listed matches meet a missing fixture's kickoff and a team
   name. Archived seasons are read when the missing fixtures predate the season
   on the page.
3. Aligns every competition read (``schedule_corroboration``) and admits what the
   alignment proves.
4. Runs the shared recovery pass (``result_recovery.run_recovery``): retained
   evidence is replayed first and listings are requested only inside their window.

Every response is retained byte for byte. A match is offered to identity
resolution only when it resolves to one verified fixture, so unrelated listings
never become review cases. Checkpoints live in
``football.product_provider_refresh_state``: an interrupted run resumes at the
work that is still due, and failures back off per resource.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from psycopg import Error

from football.product.domain import normalize_team_name
from football.product.fixture_reconciliation import reconcile_product_fixtures
from football.product.operational_support import SyncCounts
from football.product.result_recovery import (
    RecoveryRequest,
    operational_route,
    run_recovery,
)
from football.product.schedule_corroboration import PAIR_WINDOW, corroborate_competition
from football.providers.base import ProviderFetchError
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway import (
    DAY_WINDOW,
    SoccerwayClient,
    SoccerwayIncomplete,
    SoccerwayResponse,
    normalize_soccerway_matches,
    response_competitions,
)

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync

PROVIDER = "soccerway"
COMPETITIONS_PER_RUN = 6
# How long a successful read stays fresh: today's listing changes by the minute,
# a week-old one rarely; a competition is read again twice a day while it holds
# missing finals.
COMPETITION_REFRESH = timedelta(hours=12)
UNALIGNED_REFRESH = timedelta(days=3)
FAILURE_BACKOFF = (timedelta(minutes=30), timedelta(hours=6))
# Historical backfill (SOCCERWAY_BACKFILL) has its own schedule and request budget.
# An archived season rarely changes, so a complete read stays fresh for a month.
BACKFILL_REQUESTS = 40
ARCHIVE_REFRESH = timedelta(days=30)
# A competition is proposed for backfill when this many of its distinct listed team
# names are names or aliases of one MatchForge competition with missing finals.
# Names only propose; schedule corroboration decides.
BACKFILL_NAME_OVERLAP = 3


def listing_refresh(age_days: int) -> timedelta:
    if age_days <= 1:
        return timedelta(minutes=15)
    if age_days <= 3:
        return timedelta(hours=3)
    return timedelta(hours=12)


@dataclass(slots=True)
class _Run:
    sync: OperationalProviderSync
    client: SoccerwayClient
    counts: SyncCounts
    listings: dict[date, SoccerwayResponse]
    read: set[str]
    rejected: dict[str, str]
    errors: dict[str, str]


def recover_soccerway_results(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    limit: int,
    day: date | None = None,
    fixture_id: UUID | None = None,
    routes: Sequence[str] = (),
) -> dict[str, object]:
    """One bounded Soccerway acquisition, alignment and recovery pass.

    ``routes`` names competition result pages to read now (for example an
    archived season, ``england/premier-league-2015-2016``) instead of the
    automatically targeted ones.
    """
    run = _Run(sync, client, SyncCounts(), {}, set(), {}, {})
    today = datetime.now(UTC).date()
    for age in range(DAY_WINDOW + 1):
        listed = today - timedelta(days=age)
        if day is None or day == listed:
            _read_listing(run, listed, forced=day is not None)
    forced = bool(routes) or fixture_id is not None
    targets = [_Target(route, None, None) for route in routes] or _targets(sync, fixture_id)
    competitions: dict[str, str] = {}
    for target in targets[: len(routes) or COMPETITIONS_PER_RUN]:
        read = _read_competition(run, target.route, forced=forced)
        if read is None:
            continue
        competitions[target.route] = read
        for season in _archived_seasons(run, target, read):
            if _read_competition(run, season, forced=forced) is not None:
                competitions[season] = read
    admitted = {competition: _admitted(sync, competition) for competition in run.read}
    corroborated = {
        competition: corroborate_competition(sync, competition, run.counts)
        for competition in sorted(run.read)
    }
    for route, competition in competitions.items():
        if not admitted[competition] and corroborated[competition]["reason"] != "ALIGNED":
            # An unproven competition is read again only after listings accrue.
            _defer(sync, f"competition-results:{route}", UNALIGNED_REFRESH)
    recovery = run_recovery(
        replace(
            operational_route(sync, lambda listed: _listing(run, listed), _normalize(run)),
            requestable=client.requestable,
        ),
        RecoveryRequest(limit, day, fixture_id),
    )
    if run.rejected:
        run.counts.failure_reasons["SOCCERWAY_MATCH_REJECTED"] = len(run.rejected)
    return {
        **recovery,
        "acquisition": run.counts.to_dict(),
        "listings_read": sorted(d.isoformat() for d in run.listings),
        "competitions_read": competitions,
        "corroboration": corroborated,
        "rejected_matches": dict(sorted(run.rejected.items())[:50]),
        "errors": run.errors,
    }


def backfill_soccerway_history(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    max_requests: int = BACKFILL_REQUESTS,
) -> dict[str, object]:
    """One budgeted pass of Soccerway historical backfill, independent of recovery.

    Unlike recurring recovery it reads no daily listing, is not limited to
    competitions listed in the last fortnight, reads every archived season that
    covers a missing final, and is bounded by its own request budget. It shares
    the per-route checkpoints with recovery, so neither reads a page the other has
    just read; an interrupted pass resumes at the pages still due. Finals reach
    MatchForge through the same retention and corroboration owners as recovery's.
    """
    run = _Run(sync, client, SyncCounts(), {}, set(), {}, {})
    targets = _backfill_targets(sync)
    competitions = _read_within_budget(run, targets, max_requests)
    admitted = {competition: _admitted(sync, competition) for competition in run.read}
    corroborated = {
        competition: corroborate_competition(sync, competition, run.counts)
        for competition in sorted(run.read)
    }
    for route, competition in competitions.items():
        if not admitted[competition] and corroborated[competition]["reason"] != "ALIGNED":
            _defer(sync, f"competition-results:{route}", UNALIGNED_REFRESH)
    # Retention and corroboration apply every proven final as pages are read.
    # Backfill writes no per-fixture recovery state, so it never delays
    # recurring recovery's own schedule for a recent fixture.
    counts = run.counts
    if counts.updated or counts.history_inserted or counts.stored_observations_reconciled:
        with sync.connection.transaction():
            reconcile_product_fixtures(sync.connection)
    if run.rejected:
        run.counts.failure_reasons["SOCCERWAY_MATCH_REJECTED"] = len(run.rejected)
    return {
        "mode": "HISTORICAL_BACKFILL",
        "request_budget": max_requests,
        "targets": len(targets),
        "acquisition": run.counts.to_dict(),
        "competitions_read": competitions,
        "corroboration": corroborated,
        "rejected_matches": dict(sorted(run.rejected.items())[:50]),
        "errors": run.errors,
        "exhausted_budget": run.counts.attempted_requests >= max_requests,
    }


@dataclass(frozen=True, slots=True)
class _Target:
    route: str
    provider_competition_id: str | None
    # The oldest missing final in an admitted competition, to reach archived seasons.
    oldest_missing: datetime | None


def _archived_seasons(
    run: _Run, target: _Target, competition: str, *, cap: int | None = 2
) -> list[str]:
    """Archived season routes covering missing finals older than the current season.

    Recurring recovery reads at most ``cap`` of them a run; historical backfill
    passes ``None`` and is bounded by its request budget instead.
    """
    if target.oldest_missing is None:
        return []
    earliest = run.sync.connection.execute(
        """SELECT min(kickoff_at) FROM football.product_provider_fixture_observations
           WHERE provider_code=%s AND provider_competition_id=%s""",
        (PROVIDER, competition),
    ).fetchone()
    run.sync.connection.commit()
    if earliest is None or earliest[0] is None or target.oldest_missing >= earliest[0]:
        return []
    try:
        seasons = run.client.archive_routes(target.route)
    except (ProviderFetchError, OSError, ValueError) as failure:
        reason = "SOCCERWAY_ARCHIVE_UNAVAILABLE"
        run.counts.failure_reasons[reason] = run.counts.failure_reasons.get(reason, 0) + 1
        del failure
        return []
    years = range(target.oldest_missing.year, earliest[0].year + 1)
    return sorted(
        {
            route
            for label, route in seasons.items()
            if route != target.route and any(str(year) in label for year in years)
        },
        reverse=True,
    )[:cap]


def _normalize(run: _Run) -> Callable[[SoccerwayResponse], list[PitchApiFixture]]:
    return lambda response: normalize_soccerway_matches(response, run.rejected)


# ---------------------------------------------------------------------- acquisition


def _claim(sync: OperationalProviderSync, resource: str, *, forced: bool) -> datetime | None:
    """Take a resource whose next read is due; an operator's request takes it anyway."""
    row = sync.connection.execute(
        """INSERT INTO football.product_provider_refresh_state AS state (
               provider_code,resource_name,last_attempt_at,next_attempt_at)
           VALUES (%s,%s,clock_timestamp(),clock_timestamp()+interval '15 minutes')
           ON CONFLICT (provider_code,resource_name) DO UPDATE
           SET last_attempt_at=EXCLUDED.last_attempt_at,next_attempt_at=EXCLUDED.next_attempt_at
           WHERE state.next_attempt_at<=clock_timestamp() OR %s
           RETURNING last_attempt_at""",
        (PROVIDER, resource, forced),
    ).fetchone()
    sync.connection.commit()
    return row[0] if row is not None else None


def _release(
    sync: OperationalProviderSync,
    resource: str,
    claimed: datetime,
    fresh_for: timedelta,
    error: str | None,
) -> None:
    sync.connection.execute(
        """UPDATE football.product_provider_refresh_state
           SET last_success_at=CASE WHEN %(error)s::text IS NULL THEN clock_timestamp()
                                    ELSE last_success_at END,
               failed_requests=CASE WHEN %(error)s::text IS NULL THEN 0
                                    ELSE failed_requests+1 END,
               next_attempt_at=clock_timestamp()+CASE WHEN %(error)s::text IS NULL THEN %(fresh)s
                   ELSE LEAST(%(cap)s, %(base)s*power(2,LEAST(failed_requests,6))) END,
               last_error=%(error)s
           WHERE provider_code=%(provider)s AND resource_name=%(name)s
             AND last_attempt_at=%(claimed)s""",
        {
            "error": error,
            "fresh": fresh_for,
            "base": FAILURE_BACKOFF[0],
            "cap": FAILURE_BACKOFF[1],
            "provider": PROVIDER,
            "name": resource,
            "claimed": claimed,
        },
    )
    sync.connection.commit()


def _read_listing(run: _Run, listed: date, *, forced: bool) -> None:
    resource = f"fixtures-{listed.isoformat()}"
    claimed = _claim(run.sync, resource, forced=forced)
    if claimed is None:
        return
    error = None
    try:
        _listing(run, listed)
    except (ProviderFetchError, OSError, ValueError, Error) as failure:
        run.sync.connection.rollback()
        error = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
        run.errors[resource] = f"{type(failure).__name__}: {error}"
        run.counts.failed += 1
        run.counts.failure_reasons["SOCCERWAY_LISTING_FAILED"] = (
            run.counts.failure_reasons.get("SOCCERWAY_LISTING_FAILED", 0) + 1
        )
    age = (datetime.now(UTC).date() - listed).days
    _release(run.sync, resource, claimed, listing_refresh(age), error)


def _listing(run: _Run, listed: date) -> SoccerwayResponse:
    """The day's listing, read once per run and retained before anything is derived."""
    if listed not in run.listings:
        response = run.client.matches_by_date(listed)
        run.counts.attempted_requests += 1
        run.counts.successful_requests += 1
        run.listings[listed] = response
        _retain(run, f"fixtures-{listed.isoformat()}", response)
    return run.listings[listed]


def _read_competition(
    run: _Run, route: str, *, forced: bool, fresh_for: timedelta = COMPETITION_REFRESH
) -> str | None:
    """Read and retain one complete competition season; return its native ID."""
    resource = f"competition-results:{route}"
    claimed = _claim(run.sync, resource, forced=forced)
    if claimed is None:
        return None
    error = None
    competition = None
    try:
        responses = run.client.competition_results(route)
        run.counts.attempted_requests += len(responses)
        run.counts.successful_requests += len(responses)
        for index, response in enumerate(responses):
            _retain(run, f"{resource}:{index}", response)
        named = {c.provider_competition_id for c in response_competitions(responses[0])}
        run.read |= named
        competition = min(named) if len(named) == 1 else None
    except (ProviderFetchError, OSError, ValueError, Error) as failure:
        run.sync.connection.rollback()
        error = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
        run.errors[resource] = f"{type(failure).__name__}: {error}"
        run.counts.failed += 1
        incomplete = isinstance(failure, SoccerwayIncomplete)
        key = f"SOCCERWAY_COMPETITION_{'INCOMPLETE' if incomplete else 'FAILED'}"
        run.counts.failure_reasons[key] = run.counts.failure_reasons.get(key, 0) + 1
    _release(run.sync, resource, claimed, fresh_for, error)
    return competition if error is None else None


def _defer(sync: OperationalProviderSync, resource: str, delay: timedelta) -> None:
    sync.connection.execute(
        """UPDATE football.product_provider_refresh_state
           SET next_attempt_at=clock_timestamp()+%s
           WHERE provider_code=%s AND resource_name=%s""",
        (delay, PROVIDER, resource),
    )
    sync.connection.commit()


def _admitted(sync: OperationalProviderSync, provider_competition_id: str) -> bool:
    row = sync.connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
               WHERE m.provider_competition_id=%s AND m.valid_to IS NULL
                 AND football.product_mapping_trusted('competition',m.id,m.competition_id))""",
        (PROVIDER, provider_competition_id),
    ).fetchone()
    sync.connection.commit()
    return bool(row and row[0])


def _retain(run: _Run, resource: str, response: SoccerwayResponse) -> None:
    """Keep the bytes, register every listed competition's route, observe every match.

    A match reaches identity resolution only when it already resolves to one
    verified fixture; the rest are retained observations for later alignment.
    """
    sync = run.sync
    snapshot = sync._record_response(resource, response)
    for competition in response_competitions(response):
        if competition.route is not None:
            sync.connection.execute(
                # Registers the route the listing names; it is never itself read.
                """INSERT INTO football.product_provider_refresh_state (
                       provider_code,resource_name,last_attempt_at,next_attempt_at)
                   VALUES (%s,%s,clock_timestamp(),'infinity')
                   ON CONFLICT (provider_code,resource_name) DO NOTHING""",
                (
                    PROVIDER,
                    f"competition-route:{competition.provider_competition_id}:{competition.route}",
                ),
            )
    sync.connection.commit()
    rows = normalize_soccerway_matches(response, run.rejected)
    run.counts.fetched += len(rows)
    competitions, matches = _identities(sync, rows)
    resolvable = []
    for row in rows:
        with sync.connection.transaction():
            if (
                row.provider_competition_id in competitions or row.provider_match_id in matches
            ) and sync._resolve_fixture(row, None) is not None:
                resolvable.append(row)
            elif sync._store_observation(row, snapshot, None):
                run.counts.inserted += 1
    sync.connection.commit()
    if resolvable:
        sync._ingest_observations(resolvable, snapshot, run.counts, create_missing=False)
        sync.connection.commit()


def _identities(
    sync: OperationalProviderSync, rows: Sequence[PitchApiFixture]
) -> tuple[set[str], set[str]]:
    """Admitted competitions and mapped matches among ``rows``: only these resolve."""
    competitions = {
        row[0]
        for row in sync.connection.execute(
            """SELECT m.provider_competition_id FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
               WHERE m.provider_competition_id=ANY(%s) AND m.valid_to IS NULL
                 AND football.product_mapping_trusted('competition',m.id,m.competition_id)""",
            (PROVIDER, sorted({r.provider_competition_id for r in rows})),
        ).fetchall()
    }
    matches = {
        row[0]
        for row in sync.connection.execute(
            """SELECT m.provider_match_id FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
               WHERE m.provider_match_id=ANY(%s) AND m.valid_to IS NULL""",
            (PROVIDER, sorted({r.provider_match_id for r in rows})),
        ).fetchall()
    }
    sync.connection.commit()
    return competitions, matches


# ------------------------------------------------------------------------ targeting


def _targets(sync: OperationalProviderSync, fixture_id: UUID | None) -> list[_Target]:
    """Competition routes to read, most missing finals first.

    Admitted competitions come first; an unadmitted competition qualifies when
    one of its recently listed matches meets the kickoff and a team name or alias
    of any verified fixture in a competition with missing finals. Routes come
    from the listings' own competition headers.
    """
    params = {"provider": PROVIDER, "fixture": fixture_id, "window": PAIR_WINDOW}
    missing = """SELECT f.fixture_id,f.competition_id,f.kickoff_at,f.home_team_id,f.away_team_id
        FROM football.product_result_recovery_candidates c
        JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
        WHERE c.identity_status='VERIFIED'
          AND c.kickoff_at<statement_timestamp()-interval '2 hours'
          AND (%(fixture)s::uuid IS NULL OR c.fixture_id=%(fixture)s)"""
    admitted = sync.connection.execute(
        f"""WITH missing AS ({missing})
            SELECT m.provider_competition_id,count(*),min(x.kickoff_at)
            FROM football.competition_provider_mappings m
            JOIN football.providers p ON p.id=m.provider_id AND p.code=%(provider)s
            JOIN missing x ON x.competition_id=m.competition_id
            WHERE m.valid_to IS NULL
              AND football.product_mapping_trusted('competition',m.id,m.competition_id)
            GROUP BY 1""",
        params,
    ).fetchall()
    # Recent listed matches that meet any verified fixture of a competition with
    # missing finals: reading that competition's season can reach all of them.
    nearby = sync.connection.execute(
        f"""WITH missing AS ({missing}),
            wanted AS (SELECT competition_id,count(*) AS n FROM missing GROUP BY 1)
            SELECT o.provider_competition_id,w.competition_id,w.n,
                   o.provider_home_team_name,o.provider_away_team_name,
                   ARRAY(SELECT a.normalized_name FROM football.product_team_aliases a
                         WHERE a.team_id IN (f.home_team_id,f.away_team_id)),
                   ARRAY(SELECT t.name FROM football.product_teams t
                         WHERE t.team_id IN (f.home_team_id,f.away_team_id))
            FROM football.product_provider_fixture_observations o
            JOIN football.product_fixtures f
              ON f.kickoff_at BETWEEN o.kickoff_at-%(window)s AND o.kickoff_at+%(window)s
             AND f.identity_status='VERIFIED'
            JOIN wanted w ON w.competition_id=f.competition_id
            WHERE o.provider_code=%(provider)s AND o.canonical_fixture_id IS NULL
              AND o.observed_at>statement_timestamp()-interval '14 days'""",
        params,
    ).fetchall()
    routes = dict(
        sync.connection.execute(
            """SELECT split_part(resource_name,':',2),split_part(resource_name,':',3)
               FROM football.product_provider_refresh_state
               WHERE provider_code=%s AND resource_name LIKE 'competition-route:%%'""",
            (PROVIDER,),
        ).fetchall()
    )
    due = {
        row[0]
        for row in sync.connection.execute(
            """SELECT resource_name FROM football.product_provider_refresh_state
               WHERE provider_code=%s AND resource_name LIKE 'competition-results:%%'
                 AND next_attempt_at>clock_timestamp()""",
            (PROVIDER,),
        ).fetchall()
    }
    sync.connection.commit()
    ranked: dict[str, tuple[bool, int]] = {
        competition: (True, count) for competition, count, _ in admitted
    }
    oldest = {competition: first for competition, _, first in admitted}
    touching: dict[str, dict[UUID, int]] = {}
    for competition, canonical, missing_finals, home, away, aliases, names in nearby:
        known = set(aliases) | {normalize_team_name(name) for name in names}
        if competition not in ranked and known & {
            normalize_team_name(home),
            normalize_team_name(away),
        }:
            touching.setdefault(competition, {})[canonical] = missing_finals
    ranked.update((c, (False, max(k.values()))) for c, k in touching.items())
    ordered = sorted(ranked, key=lambda c: (not ranked[c][0], -ranked[c][1], c))
    return [
        _Target(routes[c], c, oldest.get(c))
        for c in ordered
        if c in routes and (fixture_id is not None or f"competition-results:{routes[c]}" not in due)
    ]


def _read_within_budget(run: _Run, targets: list[_Target], max_requests: int) -> dict[str, str]:
    """Read current and archived seasons, most missing finals first, within budget."""
    competitions: dict[str, str] = {}
    for target in targets:
        if run.counts.attempted_requests >= max_requests:
            break
        read = _read_competition(run, target.route, forced=False)
        if read is None:
            continue
        competitions[target.route] = read
        for season in _archived_seasons(run, target, read, cap=None):
            if run.counts.attempted_requests >= max_requests:
                break
            if _read_competition(run, season, forced=False, fresh_for=ARCHIVE_REFRESH):
                competitions[season] = read
    return competitions


def _backfill_targets(sync: OperationalProviderSync) -> list[_Target]:
    """Recovery's targets first, then competitions no recent listing touches.

    History supplies the oldest missing final, which reaches archived seasons.
    """
    history = {target.route: target for target in _history_targets(sync)}
    targets = [
        replace(
            target, oldest_missing=target.oldest_missing or history[target.route].oldest_missing
        )
        if target.route in history
        else target
        for target in _targets(sync, None)
    ]
    known = {target.route for target in targets}
    return targets + [target for route, target in history.items() if route not in known]


def _history_targets(sync: OperationalProviderSync) -> list[_Target]:
    """Every known competition route that names teams of a competition with missing finals.

    Recurring recovery needs a recent listed match at a missing fixture's kickoff;
    backfill reaches seasons that ended long ago, so it proposes any retained
    Soccerway competition sharing at least ``BACKFILL_NAME_OVERLAP`` distinct team
    names or aliases with one MatchForge competition that holds verified missing
    finals. Most missing finals first; corroboration alone admits anything.
    """
    wanted = sync.connection.execute(
        """WITH missing AS (
               SELECT f.competition_id,f.home_team_id,f.away_team_id,c.kickoff_at
               FROM football.product_result_recovery_candidates c
               JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
               WHERE c.identity_status='VERIFIED'
                 AND c.kickoff_at<statement_timestamp()-interval '2 hours'),
           -- Every verified team of the competition, not only the missing fixtures'.
           teams AS (
               SELECT DISTINCT f.competition_id,side.team_id
               FROM football.product_fixtures f,
                   LATERAL (VALUES (f.home_team_id),(f.away_team_id)) side(team_id)
               WHERE f.identity_status='VERIFIED'
                 AND f.competition_id IN (SELECT competition_id FROM missing))
           SELECT m.competition_id,m.n,m.first,
                  ARRAY(SELECT p.name FROM teams x JOIN football.product_teams p USING (team_id)
                        WHERE x.competition_id=m.competition_id),
                  ARRAY(SELECT DISTINCT a.normalized_name FROM teams x
                        JOIN football.product_team_aliases a USING (team_id)
                        WHERE x.competition_id=m.competition_id)
           FROM (SELECT competition_id,count(*) AS n,min(kickoff_at) AS first
                 FROM missing GROUP BY 1) m"""
    ).fetchall()
    listed = sync.connection.execute(
        """SELECT DISTINCT provider_competition_id,provider_home_team_name,
                  provider_away_team_name
           FROM football.product_provider_fixture_observations
           WHERE provider_code=%s AND canonical_fixture_id IS NULL""",
        (PROVIDER,),
    ).fetchall()
    routes = dict(
        sync.connection.execute(
            """SELECT split_part(resource_name,':',2),split_part(resource_name,':',3)
               FROM football.product_provider_refresh_state
               WHERE provider_code=%s AND resource_name LIKE 'competition-route:%%'""",
            (PROVIDER,),
        ).fetchall()
    )
    due = {
        row[0]
        for row in sync.connection.execute(
            """SELECT resource_name FROM football.product_provider_refresh_state
               WHERE provider_code=%s AND resource_name LIKE 'competition-results:%%'
                 AND next_attempt_at>clock_timestamp()""",
            (PROVIDER,),
        ).fetchall()
    }
    sync.connection.commit()
    names: dict[str, set[str]] = {}
    for competition, home, away in listed:
        names.setdefault(competition, set()).update(
            normalize_team_name(name) for name in (home, away) if name
        )
    known = [
        (count, first, {normalize_team_name(n) for n in teams} | set(aliases))
        for _, count, first, teams, aliases in wanted
    ]
    ranked: list[tuple[int, str, datetime]] = []
    for competition, teams in names.items():
        best = max(
            (
                (count, first)
                for count, first, known_names in known
                if len(teams & known_names) >= BACKFILL_NAME_OVERLAP
            ),
            default=None,
        )
        if best is not None and competition in routes:
            ranked.append((best[0], competition, best[1]))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [
        _Target(routes[competition], competition, first)
        for _, competition, first in ranked
        if f"competition-results:{routes[competition]}" not in due
    ]
