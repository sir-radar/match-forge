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

import hashlib
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from typing import TYPE_CHECKING, Any, TypedDict
from uuid import UUID

from psycopg import Error

from football.identity.names import normalize_team_name
from football.product.competition_identity import (
    CONTINENTS,
    CompetitionNameKey,
    competition_name_key,
    competition_name_variants,
    country_slug,
    names_agree,
)
from football.product.competition_redirects import SYNC_PROVIDERS, clubs_agree, name_tokens
from football.product.domain import stable_id
from football.product.fixture_reconciliation import (
    reconcile_product_fixtures,
    settle_fixture_identity,
)
from football.product.fixture_same_event import resolve_new_fixtures
from football.product.history_requests import HistoryDeferred
from football.product.mapping_convergence import converge_all_providers
from football.product.operational_support import FixtureObservation, SyncCounts
from football.product.result_recovery import (
    DueFixture,
    RecoveryRequest,
    operational_route,
    run_recovery,
    trusted_cross_provider_due_fixtures,
)
from football.product.schedule_corroboration import (
    ALIGNMENT_REPLAY_VERSION,
    CONFLICTING_SCHEDULE,
    INDEPENDENT_FINAL_VERSION,
    PAIR_WINDOW,
    corroborate_competition,
    record_alignment,
)
from football.product.season_identity import SEASON_CALENDAR_SUPERSESSION_VERSION
from football.product.soccerway_details import (
    RichDetailCounts,
    SoccerwayDetailTarget,
    due_soccerway_details,
    recover_soccerway_details,
)
from football.product.soccerway_discovery import ALIGNMENT_RETRY
from football.providers.base import ProviderFetchError
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway import (
    DAY_WINDOW,
    SoccerwayClient,
    SoccerwayIncomplete,
    SoccerwayResponse,
    embedded_soccerway_schedule,
    normalize_soccerway_matches,
    response_competitions,
)
from football.providers.soccerway_hybrid import (
    PATHWAY_BROWSER_RENDERED,
    PATHWAY_DIRECT_FEED,
    HybridPathTelemetry,
    render_soccerway_fallback,
    should_activate_browser,
)
from football.providers.sources.soccerway import SoccerwaySource
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks
from football.storage.raw import ImmutableFileStore

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync

PROVIDER = "soccerway"
COMPETITIONS_PER_RUN = 6
# How long a successful read stays fresh: today's listing changes by the minute,
# a week-old one rarely; a competition is read again twice a day while it holds
# missing finals.
COMPETITION_REFRESH = timedelta(hours=12)
UNALIGNED_REFRESH = ALIGNMENT_RETRY
FAILURE_BACKOFF = (timedelta(minutes=30), timedelta(hours=6))
# Historical backfill (SOCCERWAY_BACKFILL, #505) works through its backlog
# continuously: a run keeps reading until no target is due, its time budget ends
# or the source pushes back, within an hourly request ceiling. One request every
# four seconds on average, never closer than the shared two-second pacer.
BACKFILL_REQUESTS_PER_HOUR = 900
BACKFILL_SECONDS = 3000
# Spacing grows on throttling, server errors or slow pages and recovers on success.
BACKFILL_MAX_SPACING = 60.0
BACKFILL_SLOW_REQUEST_SECONDS = 8.0
BACKFILL_RATE_LIMIT_PAUSE = (60.0, 900.0)
BACKFILL_MAX_RATE_LIMITS = 3
# An archived season is read again on an adaptive schedule: soon after a read
# that found changes, then ever less often while reads return the same bytes.
# A new result dispute in its competition makes it due at once.
ARCHIVE_REFRESH_CHANGED = timedelta(days=1)
ARCHIVE_REFRESH_MIN = timedelta(days=7)
ARCHIVE_REFRESH_MAX = timedelta(days=90)
_HTTP_STATUS = re.compile(r"(?:HTTP |http_status=)(\d{3})")
# A competition is proposed for backfill when this many of its distinct listed team
# names are names or aliases of one MatchForge competition with missing finals.
# Names only propose; schedule corroboration decides.
BACKFILL_NAME_OVERLAP = 3
# Retained evidence is processed in bounded, least-recently-checked batches.
MAPPING_REPAIR_LIMIT = 40
# Independent acquisition reads yesterday, today and tomorrow before the rest.
ACQUISITION_PRIORITY_OFFSETS = (-1, 0, 1)


def listing_refresh(age_days: int) -> timedelta:
    """How long a daily listing stays fresh; negative ages are upcoming days.

    Tomorrow is read hourly and later days every three hours, so a new fixture or a
    kickoff correction waits at most that long; today and yesterday every 15 minutes.
    """
    if age_days == -1:
        return timedelta(hours=1)
    if age_days < -1:
        return timedelta(hours=3)
    if age_days <= 1:
        return timedelta(minutes=15)
    if age_days <= 3:
        return timedelta(hours=3)
    return timedelta(hours=12)


class _MappingRepair(TypedDict):
    checked: int
    applied: int
    due_after_batch: int
    outcomes: dict[str, int]


@dataclass(slots=True)
class _Run:
    sync: OperationalProviderSync
    client: SoccerwayClient
    counts: SyncCounts
    listings: dict[date, SoccerwayResponse]
    read: set[str]
    rejected: dict[str, str]
    errors: dict[str, str]
    # Backfill only: adaptive pacing, and each route's archive list for this run.
    pace: _Pace | None = None
    bounds: tuple[datetime, datetime] | None = None
    archives: dict[str, dict[str, str]] = field(default_factory=dict)
    corroborated: dict[str, dict[str, object]] = field(default_factory=dict)
    mapping_repair: _MappingRepair | None = None
    rich_details: RichDetailCounts = field(default_factory=RichDetailCounts)
    # Independent acquisition: every listed match goes through governed admission,
    # whether or not MatchForge already holds the fixture or its mapping.
    admit: bool = False
    # Score refresh: a listing is retained as evidence and only the recovery route's
    # requested, already-mapped matches are read from it. No route is registered, no
    # other match is observed and no competition is aligned.
    score_only: bool = False
    # True HTTP fetch duration for the latest competition request (excludes DB work).
    last_fetch_seconds: float | None = None
    fetch_seconds: float = 0.0
    ingest_seconds: float = 0.0
    fallback_seconds: float = 0.0
    seen_match_ids: set[str] = field(default_factory=set)
    hybrid: HybridPathTelemetry = field(default_factory=HybridPathTelemetry)


@dataclass(slots=True)
class _Pace:
    """Adaptive request spacing for one backfill run.

    It starts at the hourly ceiling's average spacing, doubles after a throttled,
    failed or slow read and eases back by a fifth after each clean one. A slow
    read measures live work outside the pacer's own wait. Throttling pauses the
    run; repeated throttling ends it as a blocker.
    """

    base: float
    spacing: float
    rate_limited: int = 0
    server_errors: int = 0
    slow_reads: int = 0
    paused_seconds: float = 0.0
    blocker: str | None = None

    def read(self, requests: int, seconds: float) -> None:
        if requests and seconds / requests > BACKFILL_SLOW_REQUEST_SECONDS:
            self.slow_reads += 1
            self.spacing = max(self.base, min(BACKFILL_MAX_SPACING, self.spacing * 2))
        else:
            self.spacing = max(self.base, self.spacing * 0.8)

    def failed(self, error: str, sleep: Callable[[float], None]) -> None:
        status = _HTTP_STATUS.search(error)
        code = int(status[1]) if status else None
        if code == 429 or code == 403:
            self.rate_limited += 1
            if self.rate_limited >= BACKFILL_MAX_RATE_LIMITS:
                self.blocker = f"SOCCERWAY_HTTP_{code}"
                return
            pause = min(
                BACKFILL_RATE_LIMIT_PAUSE[1],
                BACKFILL_RATE_LIMIT_PAUSE[0] * 4 ** (self.rate_limited - 1),
            )
            self.paused_seconds += pause
            sleep(pause)
        elif code is not None and code >= 500:
            self.server_errors += 1
        self.spacing = max(self.base, min(BACKFILL_MAX_SPACING, self.spacing * 2))

    def to_dict(self) -> dict[str, object]:
        return {
            "spacing_seconds": round(self.spacing, 2),
            "rate_limited": self.rate_limited,
            "server_errors": self.server_errors,
            "slow_reads": self.slow_reads,
            "paused_seconds": round(self.paused_seconds),
            "blocker": self.blocker,
        }


def _precheck_soccerway_score_refresh(
    sync: OperationalProviderSync,
    run: _Run,
    request: RecoveryRequest,
    window_days: frozenset[date] | None,
    *,
    score_only: bool,
    scoped_ids: tuple[UUID, ...] | None,
    routes: Sequence[str],
) -> tuple[
    dict[str, object] | None,
    frozenset[date] | None,
    list[DueFixture],
    dict[date, set[tuple[str, str, str]]],
]:
    if not (score_only and not routes):
        return None, window_days, [], {}
    cross_due, cross_targets = trusted_cross_provider_due_fixtures(
        sync.connection, "soccerway", request
    )
    if scoped_ids is None:
        return None, window_days, cross_due, cross_targets
    from football.product.result_recovery import discover_unmapped_fixtures, due_fixtures

    pre_due = list(due_fixtures(sync.connection, "soccerway", request))
    if sync.kickoff_tolerance is not None:
        pre_due.extend(
            discover_unmapped_fixtures(
                sync.connection, "soccerway", request, sync.kickoff_tolerance
            )
        )
    seen_ids = {f.fixture_id for f in pre_due}
    for fixture in cross_due:
        if fixture.fixture_id not in seen_ids:
            seen_ids.add(fixture.fixture_id)
            pre_due.append(fixture)
    if not pre_due:
        return (
            {
                "selected_dates": 0,
                "outcomes": {},
                "counts": SyncCounts().to_dict(),
                "fixtures": {},
                "acquisition": run.counts.to_dict(),
                "listings_read": [],
                "competitions_read": {},
                "corroboration": {},
                "hybrid_acquisition": run.hybrid.to_dict(),
                "rejected_matches": {},
                "errors": {},
            },
            window_days,
            [],
            {},
        )
    return None, frozenset(f.day for f in pre_due), cross_due, cross_targets


def recover_soccerway_results(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    limit: int,
    day: date | None = None,
    fixture_id: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    routes: Sequence[str] = (),
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
    score_only: bool = False,
) -> dict[str, object]:
    """One bounded Soccerway acquisition, alignment and recovery pass.

    ``score_only`` (score refresh) is the recovery pass alone: the window's daily
    listings are read and retained, and only results of existing mapped fixtures
    are applied. Nothing is acquired, aligned or admitted.

    ``routes`` names competition result pages to read now (for example an
    archived season, ``england/premier-league-2015-2016``) instead of the
    automatically targeted ones. A score refresh ``window`` reads only the daily
    listings of the UTC dates it spans and no competition pages.
    """
    scoped_ids = tuple(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    request = RecoveryRequest(limit, day, fixture_id, window, competition_root, scoped_ids)
    run = _Run(sync, client, SyncCounts(), {}, set(), {}, {}, score_only=score_only)
    competitions: dict[str, str] = {}
    window_days = _window_days(window)
    empty_summary, window_days, cross_due, cross_targets = _precheck_soccerway_score_refresh(
        sync,
        run,
        request,
        window_days,
        score_only=score_only,
        scoped_ids=scoped_ids,
        routes=routes,
    )
    if empty_summary is not None:
        return empty_summary
    try:
        _read_listings(run, day, window_days)
        forced = bool(routes) or fixture_id is not None
        targets = [_Target(route, None, None) for route in routes] or _targets(sync, fixture_id)
        if window_days is not None and not routes:
            targets = []
        for target in targets[: len(routes) or COMPETITIONS_PER_RUN]:
            read = _read_competition(run, target.route, forced=forced)
            if read is None:
                continue
            competitions[target.route] = read
            for season in _archived_seasons(run, target, read):
                if _read_competition(run, season, forced=forced) is not None:
                    competitions[season] = read
    except HistoryDeferred as deferral:
        run.errors["provider"] = f"{deferral} until {deferral.until.isoformat()}"
    corroborated = {} if score_only else _corroborate(run, competitions)
    recovery = run_recovery(
        replace(
            operational_route(
                sync,
                lambda listed: _listing(run, listed),
                _normalize(run),
                cross_targets=cross_targets,
                cross_due=cross_due,
            ),
            requestable=client.requestable,
        ),
        request,
    )
    if run.rejected:
        run.counts.failure_reasons["SOCCERWAY_MATCH_REJECTED"] = len(run.rejected)
    if getattr(sync, "missing_mappings_detected", None):
        recovery["missing_mappings_detected"] = list(sync.missing_mappings_detected)
    return {
        **recovery,
        "acquisition": run.counts.to_dict(),
        "listings_read": sorted(d.isoformat() for d in run.listings),
        "competitions_read": competitions,
        "corroboration": corroborated,
        "hybrid_acquisition": run.hybrid.to_dict(),
        "rejected_matches": dict(sorted(run.rejected.items())[:50]),
        "errors": run.errors,
    }


def _read_listings(run: _Run, day: date | None, window_days: frozenset[date] | None) -> None:
    """Read the recent daily listings in scope; a requested date is read even if fresh.

    A score refresh keeps the listings' freshness pacing: recovery itself still
    requests a date whose fixtures need it, so repeated refreshes add no reads.
    """
    today = datetime.now(UTC).date()
    for age in range(DAY_WINDOW + 1):
        listed = today - timedelta(days=age)
        if window_days is not None:
            if listed in window_days:
                _read_listing(run, listed, forced=False)
        elif day is None or day == listed:
            _read_listing(run, listed, forced=day is not None)


def _window_days(window: tuple[datetime, datetime] | None) -> frozenset[date] | None:
    """UTC dates whose daily listing can hold a kickoff inside ``window``."""
    if window is None:
        return None
    start = window[0].astimezone(UTC).date()
    end = (window[1] - timedelta(microseconds=1)).astimezone(UTC).date()
    return frozenset(start + timedelta(days=n) for n in range((end - start).days + 1))


def backfill_soccerway_history(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    requests_per_hour: int = BACKFILL_REQUESTS_PER_HOUR,
    seconds: float = BACKFILL_SECONDS,
    max_requests: int | None = None,
    dates: tuple[date, date] | None = None,
    yield_to_manual: bool = False,
    previous_spacing: float = 0.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """Drain due retained mapping repair and season reads through the shared owners.

    It reads upcoming daily listings for dates holding unmapped fixtures,
    and is not limited to competitions listed in the last fortnight. It reads every archived season
    that covers a missing final, most missing finals first and newest season
    first. A run makes passes until a pass finds nothing due, its time budget
    (``seconds``) ends, its request budget (the hourly ceiling over that time, or
    ``max_requests``) is spent, or the source keeps throttling it. Every read is
    checkpointed per route and shared with recovery, so neither reads a page the
    other just read and an interrupted run resumes at the pages still due.
    Each unscoped pass replays a batch of retained evidence before selecting
    routes. Verified bindings and retained finals use the shared corroboration
    and score owners. A repair can make new routes eligible in the same run.
    """
    started = clock()
    budget = max_requests or max(1, int(requests_per_hour * seconds / 3600))
    base = max(sync.pacer.interval, 3600 / max(1, requests_per_hour))
    run = _Run(
        sync, client, SyncCounts(), {}, set(), {}, {}, pace=_Pace(base, max(base, previous_spacing))
    )
    run.bounds = _backfill_bounds(dates)
    if yield_to_manual or dates is not None:
        sync.progress("Selecting due Soccerway competition seasons")
    competitions, corroborated, passes, ended, targets = _backfill_passes(
        run, budget, started + seconds, clock, sleep, yield_to_manual
    )
    counts = run.counts
    if run.bounds is None and (
        counts.updated or counts.history_inserted or counts.stored_observations_reconciled
    ):
        with sync.connection.transaction():
            reconcile_product_fixtures(sync.connection)
        settle_fixture_identity(sync.connection)
    if run.rejected:
        run.counts.failure_reasons["SOCCERWAY_MATCH_REJECTED"] = len(run.rejected)
    elapsed = max(clock() - started, 1e-9)
    return {
        "mode": "HISTORICAL_BACKFILL",
        "full_history": dates is None,
        "from_date": dates[0].isoformat() if dates else None,
        "date": dates[1].isoformat() if dates else None,
        "elapsed_seconds": round(elapsed, 3),
        "request_budget": budget,
        "requests_per_hour_ceiling": requests_per_hour,
        "requests_per_hour": round(counts.attempted_requests * 3600 / elapsed, 1),
        "passes": passes,
        "targets": targets,
        "completed_targets": len(competitions),
        "remaining_targets": max(0, targets - len(competitions)),
        "remaining_fixtures": _remaining_scoped_results(run),
        "ended": ended,
        "pacing": run.pace.to_dict() if run.pace else None,
        "acquisition": counts.to_dict(),
        "competitions_read": competitions,
        "listings_read": sorted(day.isoformat() for day in run.listings),
        "corroboration": corroborated,
        "mapping_repair": run.mapping_repair or {},
        "rich_details": {
            "requests": run.rich_details.requests,
            "fixtures_checked": run.rich_details.fixtures,
            "resources": {
                kind: len(fixtures) for kind, fixtures in run.rich_details.resources.items()
            },
            "findings": dict(run.rich_details.findings),
            "errors": dict(run.rich_details.errors),
        },
        "rejected_matches": dict(sorted(run.rejected.items())[:50]),
        "errors": run.errors,
        "exhausted_budget": ended == "REQUEST_BUDGET",
    }


def _backfill_bounds(dates: tuple[date, date] | None) -> tuple[datetime, datetime] | None:
    if dates is None:
        return None
    first, last = dates
    if first > last:
        raise ValueError("from_date must not be after date")
    return datetime.combine(first, day_time.min, UTC), datetime.combine(last, day_time.max, UTC)


def _backfill_passes(
    run: _Run,
    budget: int,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    yield_to_manual: bool,
) -> tuple[dict[str, str], dict[str, dict[str, object]], int, str, int]:
    sync = run.sync
    competitions: dict[str, str] = {}
    corroborated: dict[str, dict[str, object]] = {}
    passes, ended, targets = 0, "NO_DUE_RESULT_ROUTES", 0
    while True:
        before = run.counts.attempted_requests
        passes += 1
        try:
            read, repair_progress, target_count = _backfill_pass(
                run, budget, deadline, clock, sleep, yield_to_manual, first=passes == 1
            )
        except HistoryDeferred as deferral:
            ended = str(deferral)
            run.errors["provider"] = f"{deferral} until {deferral.until.isoformat()}"
            corroborated.update(run.corroborated)
            break
        targets = max(targets, target_count)
        competitions.update(read)
        corroborated.update(run.corroborated)
        corroborated.update(_corroborate(run, read))
        run.corroborated.clear()
        pace = run.pace
        if pace is not None and pace.blocker is not None:
            ended = pace.blocker
            break
        if yield_to_manual and _manual_backfill_waiting(sync):
            ended = "MANUAL_QUEUED"
            break
        if run.counts.attempted_requests >= budget:
            ended = "REQUEST_BUDGET"
            break
        if clock() >= deadline:
            ended = "TIME_BUDGET"
            break
        if run.counts.attempted_requests == before and not repair_progress:
            break
    return competitions, corroborated, passes, ended, targets


def _backfill_pass(
    run: _Run,
    budget: int,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    yield_to_manual: bool,
    *,
    first: bool,
) -> tuple[dict[str, str], bool, int]:
    attempted = run.counts.attempted_requests

    def spent() -> bool:
        return _backfill_budget_spent(run, budget, deadline, clock(), yield_to_manual, attempted)

    def manual_waiting() -> bool:
        # A queued manual run takes the lane before each slow step (mapping repair,
        # target selection), not only after this pass's next request.
        return yield_to_manual and _manual_backfill_waiting(run.sync)

    if manual_waiting():
        return {}, False, 0
    if first and run.bounds is None and not spent():
        # Start one old fixture before expensive mapping replay. One request
        # leaves the rest of the run budget for results and resumed details.
        latest = datetime.now(UTC) - timedelta(days=DAY_WINDOW)
        historical = due_soccerway_details(run.sync, (None, latest), 1)
        _read_rich_details(
            run,
            lambda: spent() or run.counts.attempted_requests > attempted,
            limit=1,
            targets=historical,
        )
    if spent():
        return {}, False, 0

    repair = run.bounds is None and _repair_backfill_pass(run)
    if manual_waiting():
        return {}, repair, 0
    pending = (
        _backfill_targets(run.sync, bounds=run.bounds)
        if run.bounds
        else _backfill_targets(run.sync)
    )
    count = len(pending)
    if manual_waiting():
        return {}, repair, count
    # Keep advancing retained batches when one network traversal could use
    # the rest of the run. The full target order is recomputed next pass.
    if run.mapping_repair and run.mapping_repair["due_after_batch"]:
        pending = pending[:1]
    read = _read_within_budget(
        run,
        pending,
        budget,
        deadline=deadline,
        clock=clock,
        sleep=sleep,
        yield_to_manual=yield_to_manual,
    )
    return read, repair, count


def _repair_backfill_pass(run: _Run) -> bool:
    batch = repair_soccerway_mappings(run.sync, run.counts)
    previous = run.mapping_repair
    if previous is None:
        run.mapping_repair = batch
    else:
        outcomes = Counter(previous["outcomes"])
        outcomes.update(batch["outcomes"])
        run.mapping_repair = {
            "checked": previous["checked"] + batch["checked"],
            "applied": previous["applied"] + batch["applied"],
            "due_after_batch": batch["due_after_batch"],
            "outcomes": dict(sorted(outcomes.items())),
        }
    return batch["applied"] > 0 or batch["due_after_batch"] > 0


def repair_soccerway_mappings(
    sync: OperationalProviderSync,
    counts: SyncCounts,
    *,
    limit: int = MAPPING_REPAIR_LIMIT,
) -> _MappingRepair:
    """Recheck Soccerway competitions against retained evidence; request nothing (#505).

    Any competition with validated unbound observations can be rechecked.
    Least recently checked come first, with scored finals prioritized among
    equally recent candidates. Corroboration decides what may bind and settles
    each proven final through the usual owners.
    """
    rows = sync.connection.execute(
        """WITH provider AS (
               SELECT id FROM football.providers WHERE code=%(provider)s
           ), team_changes AS MATERIALIZED (
               SELECT m.provider_team_id,max(i.decided_at) AS changed_at
               FROM football.team_provider_mappings m JOIN provider p ON p.id=m.provider_id
               JOIN football.product_identity_admissions i
                 ON i.entity_type='team' AND i.mapping_id=m.id
               WHERE m.valid_to IS NULL
               GROUP BY m.provider_team_id
           ), competition_changes AS MATERIALIZED (
               SELECT m.provider_competition_id,max(i.decided_at) AS changed_at
               FROM football.competition_provider_mappings m JOIN provider p ON p.id=m.provider_id
               JOIN football.product_identity_admissions i
                 ON i.entity_type='competition' AND i.mapping_id=m.id
               WHERE m.valid_to IS NULL
               GROUP BY m.provider_competition_id
           ), unbound AS (
               SELECT o.provider_competition_id,count(*) AS n,max(o.observed_at) AS latest,
                      max(greatest(h.changed_at,w.changed_at)) AS team_identity_changed_at,
                      bool_or(o.canonical_status='FINISHED' AND o.home_score IS NOT NULL
                              AND o.away_score IS NOT NULL) AS has_final
               FROM football.product_provider_fixture_observations o
               JOIN football.source_snapshots s
                 ON s.id=o.source_snapshot_id AND s.status='validated'
               LEFT JOIN team_changes h ON h.provider_team_id=o.provider_home_team_id
               LEFT JOIN team_changes w ON w.provider_team_id=o.provider_away_team_id
               WHERE o.provider_code=%(provider)s AND o.canonical_fixture_id IS NULL
               GROUP BY 1)
           SELECT u.provider_competition_id,count(*) OVER () FROM unbound u
           LEFT JOIN football.product_provider_competition_alignments a
             ON a.provider_code=%(provider)s AND a.provider_competition_id=u.provider_competition_id
           LEFT JOIN competition_changes c ON c.provider_competition_id=u.provider_competition_id
           WHERE (a.checked_at IS NULL OR u.latest>a.checked_at
                  OR greatest(u.team_identity_changed_at,c.changed_at)>a.checked_at
                  OR a.checked_at+%(retry)s<=statement_timestamp()
                  OR (a.reason='ALIGNED'
                      AND a.evidence->>'alignment_replay_version' IS DISTINCT FROM %(replay)s)
                  OR (a.reason=%(conflicting)s
                      AND a.evidence->>'independent_final_rechecked'
                          IS DISTINCT FROM %(independent_final)s)
                  OR (jsonb_typeof(a.evidence->'refused')='number'
                      AND a.evidence->'refused'>'0'::jsonb
                      AND a.evidence->>'season_calendar_rechecked' IS DISTINCT FROM %(policy)s)
                  OR EXISTS (
                      SELECT 1 FROM football.competition_provider_mappings m
                      JOIN football.providers p ON p.id=m.provider_id AND p.code=%(provider)s
                      JOIN football.product_fixtures f ON f.competition_id=m.competition_id
                      WHERE m.provider_competition_id=u.provider_competition_id
                        AND m.valid_to IS NULL
                        AND f.updated_at>a.checked_at
                        AND f.identity_status='VERIFIED'
                        AND NOT EXISTS (
                            SELECT 1 FROM football.match_provider_mappings b
                            WHERE b.provider_id=p.id AND b.match_id=f.fixture_id
                              AND b.valid_to IS NULL)))
           ORDER BY a.checked_at NULLS FIRST,u.has_final DESC,u.n DESC,u.provider_competition_id
           LIMIT %(limit)s""",
        {
            "provider": PROVIDER,
            "limit": limit,
            "retry": UNALIGNED_REFRESH,
            "replay": ALIGNMENT_REPLAY_VERSION,
            "conflicting": CONFLICTING_SCHEDULE,
            "independent_final": INDEPENDENT_FINAL_VERSION,
            "policy": SEASON_CALENDAR_SUPERSESSION_VERSION,
        },
    ).fetchall()
    sync.connection.commit()
    outcomes: dict[str, int] = {}
    applied = 0
    total = len(rows)
    for idx, (competition, _) in enumerate(rows, start=1):
        sync.progress(f"Repairing Soccerway competition mappings ({idx}/{total})")
        outcome = _corroborate_retained(sync, competition, counts)
        reason = str(outcome.get("reason"))
        outcomes[reason] = outcomes.get(reason, 0) + 1
        applied += int(outcome.get("applied") or 0)
    return {
        "checked": len(rows),
        "applied": applied,
        "due_after_batch": rows[0][1] - len(rows) if rows else 0,
        "outcomes": dict(sorted(outcomes.items())),
    }


def _corroborate(run: _Run, competitions: dict[str, str]) -> dict[str, dict[str, object]]:
    """Align every competition read this pass; defer a season that is still unproven."""
    sync = run.sync
    read = set(run.read)
    admitted = {competition: _admitted(sync, competition) for competition in read}
    corroborated = {
        competition: _corroborate_retained(sync, competition, run.counts, bounds=run.bounds)
        for competition in sorted(read)
    }
    run.read.clear()
    for route, competition in competitions.items():
        found = corroborated.get(competition)
        if found and not admitted[competition] and found["reason"] != "ALIGNED":
            _defer(sync, f"competition-results:{route}", UNALIGNED_REFRESH)
    return corroborated


def _corroborate_retained(
    sync: OperationalProviderSync,
    competition: str,
    counts: SyncCounts,
    *,
    bounds: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    # A scoped application must not advance the full-competition checkpoint.
    if bounds is not None:
        return corroborate_competition(sync, competition, counts, bounds=bounds)
    checkpoint = sync.connection.execute("SELECT clock_timestamp()").fetchone()
    assert checkpoint is not None
    outcome = corroborate_competition(sync, competition, counts)
    record_alignment(sync, competition, outcome, checkpoint[0])
    return outcome


@dataclass(frozen=True, slots=True)
class _Target:
    route: str
    provider_competition_id: str | None
    # The oldest missing final in an admitted competition, to reach archived seasons.
    oldest_missing: datetime | None
    upcoming: bool = False


def _archived_seasons(
    run: _Run, target: _Target, competition: str, *, cap: int | None = 2
) -> list[str]:
    """Archived season routes covering missing finals older than the current season.

    Recurring recovery reads at most ``cap`` of them a run; historical backfill
    passes ``None`` and is bounded by its request budget instead.
    """
    if target.oldest_missing is None and run.bounds is None:
        return []
    earliest = run.sync.connection.execute(
        """SELECT min(o.kickoff_at) FROM football.product_provider_fixture_observations o
           JOIN football.source_snapshots s ON s.id=o.source_snapshot_id
           WHERE o.provider_code=%s AND o.provider_competition_id=%s
             AND s.source_identity LIKE %s""",
        (PROVIDER, competition, f"competition-results:{target.route}:%"),
    ).fetchone()
    run.sync.connection.commit()
    if run.bounds is None and (
        earliest is None
        or target.oldest_missing is None
        or (earliest[0] is not None and target.oldest_missing >= earliest[0])
    ):
        return []
    if target.route not in run.archives:
        try:
            run.archives[target.route] = run.client.archive_routes(target.route)
        except HistoryDeferred:
            raise
        except (ProviderFetchError, OSError, ValueError) as failure:
            reason = "SOCCERWAY_ARCHIVE_UNAVAILABLE"
            run.counts.failure_reasons[reason] = run.counts.failure_reasons.get(reason, 0) + 1
            del failure
            return []
    seasons = run.archives[target.route]
    if run.bounds is not None:
        first, last = (bound.year for bound in run.bounds)
    else:
        assert target.oldest_missing is not None and earliest is not None
        first = target.oldest_missing.year
        last = earliest[0].year if earliest[0] else datetime.now(UTC).year
    years = range(first, last + 1)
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


def _defer_claim(
    sync: OperationalProviderSync, resource: str, claimed: datetime, until: datetime
) -> None:
    sync.connection.execute(
        """UPDATE football.product_provider_refresh_state SET next_attempt_at=%s
           WHERE provider_code=%s AND resource_name=%s AND last_attempt_at=%s""",
        (until, PROVIDER, resource, claimed),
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
    except HistoryDeferred as deferral:
        _defer_claim(run.sync, resource, claimed, deferral.until)
        raise
    except (ProviderFetchError, OSError, ValueError, Error) as failure:
        run.sync.connection.rollback()
        error = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
        run.errors[resource] = f"{type(failure).__name__}: {error}"
        run.counts.failed += 1
        run.counts.failure_reasons["SOCCERWAY_LISTING_FAILED"] = (
            run.counts.failure_reasons.get("SOCCERWAY_LISTING_FAILED", 0) + 1
        )
    now = datetime.now(UTC)
    age = (now.date() - listed).days
    fresh_for = listing_refresh(age)
    if age < 0:
        # Never fresh past the start of the listed day, when it becomes today.
        fresh_for = min(fresh_for, datetime.combine(listed, day_time.min, UTC) - now)
    _release(run.sync, resource, claimed, fresh_for, error)


def _listing(run: _Run, listed: date) -> SoccerwayResponse:
    """The day's listing, read once per run and retained before anything is derived."""
    if listed not in run.listings:
        run.counts.attempted_requests += 1
        t0 = time.monotonic()
        response = run.client.matches_by_date(listed)
        run.fetch_seconds += time.monotonic() - t0
        run.counts.successful_requests += 1
        run.listings[listed] = response
        if run.score_only:
            # Evidence only; the recovery route applies the requested matches.
            run.sync._record_response(f"fixtures-{listed.isoformat()}", response)
            run.sync.connection.commit()
        else:
            _retain(run, f"fixtures-{listed.isoformat()}", response, requested_day=listed)
    return run.listings[listed]


def _read_competition(
    run: _Run,
    route: str,
    *,
    forced: bool,
    fresh_for: timedelta = COMPETITION_REFRESH,
    adaptive: bool = False,
    fixtures: bool = False,
) -> str | None:
    """Read and retain one complete competition list; return its native ID.

    With ``adaptive`` (archived seasons) the season stays fresh for longer each
    time its pages come back unchanged, and only a day after they changed.
    """
    section = "fixtures" if fixtures else "results"
    resource = f"competition-{section}:{route}"
    previous = _previous_freshness(run.sync, resource) if adaptive else None
    claimed = _claim(run.sync, resource, forced=forced)
    if claimed is None:
        return None
    error = None
    competition = None
    run.last_fetch_seconds = None
    try:
        retained = _reuse_retained_fixtures(run, route, fresh_for) if fixtures else None
        if retained is not None:
            competition, fresh_for = retained
            run.last_fetch_seconds = 0.0
        else:
            fetch = run.client.competition_fixtures if fixtures else run.client.competition_results
            fetch_started = time.monotonic() - run.sync.pacer.waited_seconds
            responses = fetch(route)
            run.last_fetch_seconds = max(
                0.0, time.monotonic() - run.sync.pacer.waited_seconds - fetch_started
            )
            run.counts.attempted_requests += len(responses)
            run.counts.successful_requests += len(responses)
            unchanged = adaptive and _unchanged(run.sync, resource, responses)
            for index, response in enumerate(responses):
                _retain(run, f"{resource}:{index}", response)
            named = {c.provider_competition_id for c in response_competitions(responses[0])}
            run.read |= named
            competition = min(named) if len(named) == 1 else None
            if adaptive:
                fresh_for = archive_refresh(previous, unchanged=unchanged)
    except HistoryDeferred as deferral:
        _defer_claim(run.sync, resource, claimed, deferral.until)
        raise
    except (ProviderFetchError, OSError, ValueError, Error) as failure:
        run.sync.connection.rollback()
        incomplete = isinstance(failure, SoccerwayIncomplete)
        recovered_ok, fallback_comp = _try_browser_competition_fallback(
            run, route, section, resource, incomplete=incomplete
        )
        if recovered_ok:
            competition = fallback_comp
        else:
            error = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
            run.errors[resource] = f"{type(failure).__name__}: {error}"
            run.counts.failed += 1
            if isinstance(failure, (ProviderFetchError, OSError)):
                run.counts.attempted_requests += 1
            key = f"SOCCERWAY_COMPETITION_{'INCOMPLETE' if incomplete else 'FAILED'}"
            run.counts.failure_reasons[key] = run.counts.failure_reasons.get(key, 0) + 1
    _release(run.sync, resource, claimed, fresh_for, error)
    return competition if error is None else None


def _try_browser_competition_fallback(
    run: _Run,
    route: str,
    section: str,
    resource: str,
    *,
    incomplete: bool,
) -> tuple[bool, str | None]:
    reason = should_activate_browser(
        primary_failed=not incomplete, enumeration_complete=not incomplete
    )
    if reason is None:
        return False, None
    run.hybrid.browser_activations += 1
    run.hybrid.activation_reasons.append(reason)
    t0 = time.monotonic()
    responses = render_soccerway_fallback(f"{SoccerwaySource.BASE_URL}{route}/{section}/")
    elapsed = time.monotonic() - t0
    run.hybrid.duration_seconds_by_pathway[PATHWAY_BROWSER_RENDERED] = (
        run.hybrid.duration_seconds_by_pathway.get(PATHWAY_BROWSER_RENDERED, 0.0) + elapsed
    )
    if not responses:
        run.hybrid.browser_failures += 1
        return False, None
    for index, response in enumerate(responses):
        _retain(run, f"{resource}:browser:{index}", response)
    run.hybrid.browser_successes += 1
    run.hybrid.pathway_used = PATHWAY_BROWSER_RENDERED
    named = {
        c.provider_competition_id for response in responses for c in response_competitions(response)
    }
    run.read |= named
    return True, (min(named) if len(named) == 1 else None)


def _reuse_retained_fixtures(
    run: _Run, route: str, fresh_for: timedelta
) -> tuple[str | None, timedelta] | None:
    """Replay a results page's embedded schedule through the existing fixture lease."""
    sync = run.sync
    resource = f"competition-results:{route}:0"
    row = sync.connection.execute(
        """SELECT s.manifest_path,r.sha256,r.size_bytes,s.acquired_at,statement_timestamp()
           FROM football.source_snapshots s
           JOIN football.providers p ON p.id=s.provider_id AND p.code=%s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
             AND r.provider_path=s.source_identity AND r.sha256=s.manifest_sha256
           WHERE s.source_identity=%s AND s.status='validated' AND r.media_type='text/html'
             AND s.acquired_at >= statement_timestamp() - %s
           ORDER BY s.acquired_at DESC LIMIT 1""",
        (PROVIDER, resource, fresh_for),
    ).fetchone()
    sync.connection.commit()
    if row is None:
        return None
    path, digest, size, acquired, checked = row
    try:
        with ImmutableFileStore(sync.data_root).path_for(path).open("rb") as source:
            raw = source.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("retained results page checksum differs")
    except (OSError, ValueError):
        reason = "SOCCERWAY_RETAINED_SCHEDULE_UNREADABLE"
        run.counts.failure_reasons[reason] = run.counts.failure_reasons.get(reason, 0) + 1
        return None
    schedule = embedded_soccerway_schedule(raw)
    if schedule is None:
        return None
    feed, complete = schedule
    response = SoccerwayResponse(
        f"{SoccerwaySource.BASE_URL}{route}/results/", acquired, digest, raw, "text/html", (feed,)
    )
    _retain(run, resource, response)
    named = {c.provider_competition_id for c in response_competitions(response)}
    run.read |= named
    if not complete:
        return None
    competition = min(named) if len(named) == 1 else None
    return competition, fresh_for - (checked - acquired)


def archive_refresh(previous: timedelta | None, *, unchanged: bool) -> timedelta:
    """How long an archived season stays fresh after a complete read."""
    if previous is None:
        return ARCHIVE_REFRESH_MIN
    if not unchanged:
        return ARCHIVE_REFRESH_CHANGED
    return min(ARCHIVE_REFRESH_MAX, max(ARCHIVE_REFRESH_MIN, previous * 2))


def _previous_freshness(sync: OperationalProviderSync, resource: str) -> timedelta | None:
    """The freshness the last complete read of ``resource`` was given, if any."""
    row = sync.connection.execute(
        """SELECT next_attempt_at-last_success_at FROM football.product_provider_refresh_state
           WHERE provider_code=%s AND resource_name=%s AND last_success_at IS NOT NULL
             AND last_error IS NULL AND next_attempt_at<'infinity'""",
        (PROVIDER, resource),
    ).fetchone()
    sync.connection.commit()
    return row[0] if row is not None else None


def _unchanged(
    sync: OperationalProviderSync, resource: str, responses: Sequence[SoccerwayResponse]
) -> bool:
    """Whether every page of this read was already retained byte for byte."""
    provider_id = stable_id("provider", PROVIDER)
    row = sync.connection.execute(
        """SELECT count(*) FROM football.source_snapshots
           WHERE provider_id=%s AND (source_identity,source_revision) IN (
               SELECT * FROM unnest(%s::text[],%s::text[]))""",
        (
            provider_id,
            [f"{resource}:{index}" for index in range(len(responses))],
            [response.sha256 for response in responses],
        ),
    ).fetchone()
    sync.connection.commit()
    return bool(row and row[0] == len(responses))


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


def refresh_soccerway_catalog(
    sync: OperationalProviderSync, client: SoccerwayClient
) -> dict[str, object]:
    """Refresh and persist public competition route candidates before the scheduled sweep."""
    resource = "competition-catalog"
    claimed = _claim(sync, resource, forced=False)
    if claimed is None:
        return {"status": "NOT_DUE"}
    try:
        response, routes = client.competition_catalog()
        sync._record_response(resource, response)
        sync.connection.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code,resource_name,last_attempt_at,next_attempt_at)
               SELECT %s,'competition-catalog-route:'||route,clock_timestamp(),'infinity'
               FROM unnest(%s::text[]) AS route
               ON CONFLICT (provider_code,resource_name) DO NOTHING""",
            (PROVIDER, sorted(routes)),
        )
        sync.connection.commit()
    except HistoryDeferred as deferral:
        _defer_claim(sync, resource, claimed, deferral.until)
        return {"status": "DEFERRED", "reason": str(deferral), "until": deferral.until.isoformat()}
    except (ProviderFetchError, OSError, ValueError, Error) as failure:
        sync.connection.rollback()
        error = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
        _release(sync, resource, claimed, UNALIGNED_REFRESH, error)
        return {"status": "FAILED", "reason": error}
    _release(sync, resource, claimed, UNALIGNED_REFRESH, None)
    return {"status": "REFRESHED", "routes": len(routes)}


def register_soccerway_routes(sync: OperationalProviderSync, response: SoccerwayResponse) -> None:
    """Record the competition routes named by retained Soccerway evidence."""
    resources = sorted(
        f"competition-route:{c.provider_competition_id}:{c.route}"
        for c in response_competitions(response)
        if c.route is not None
    )
    if resources:
        sync.connection.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code,resource_name,last_attempt_at,next_attempt_at)
               SELECT %s,resource,clock_timestamp(),'infinity'
               FROM unnest(%s::text[]) AS resource
               ON CONFLICT (provider_code,resource_name) DO NOTHING""",
            (PROVIDER, resources),
        )


def _deduplicate_admitted_rows(
    run: _Run, rows: Sequence[PitchApiFixture]
) -> Sequence[PitchApiFixture]:
    if not run.admit:
        return rows
    deduped = []
    for row in rows:
        if row.provider_match_id not in run.seen_match_ids:
            run.seen_match_ids.add(row.provider_match_id)
            deduped.append(row)
    return deduped


def _retain(
    run: _Run, resource: str, response: SoccerwayResponse, *, requested_day: date | None = None
) -> None:
    """Keep the bytes, register every listed competition's route, observe every match.

    A match reaches identity resolution only when it already resolves to one
    verified fixture; the rest are retained observations for later alignment.
    """
    sync = run.sync
    snapshot = sync._record_response(resource, response)
    register_soccerway_routes(sync, response)
    sync.connection.commit()
    rows = _deduplicate_admitted_rows(
        run, normalize_soccerway_matches(response, run.rejected, requested_day=requested_day)
    )
    run.counts.fetched += len(rows)
    if run.bounds is not None:
        for row in rows:
            if sync._store_observation(row, snapshot, None):
                run.counts.inserted += 1
        sync.connection.commit()
        return
    if run.admit:
        _admit(run, rows, snapshot)
        return
    competitions, matches = _identities(sync, rows)
    resolvable = []
    for row in rows:
        with sync.connection.transaction():
            if row.provider_match_id in matches and sync._resolve_fixture(row, None) is not None:
                resolvable.append(row)
                continue
            if sync._store_observation(row, snapshot, None):
                run.counts.inserted += 1
                if row.provider_competition_id in competitions:
                    run.read.add(row.provider_competition_id)
    sync.connection.commit()
    if resolvable:
        sync._ingest_observations(resolvable, snapshot, run.counts, create_missing=False)
        sync.connection.commit()


def _admit(run: _Run, rows: Sequence[PitchApiFixture], snapshot: UUID) -> None:
    """Admit listed matches through the shared governed identity pathway.

    Resolution, provider-scoped admission, kickoff revision and same-match
    consolidation are the operational owners'; this only stops requiring an
    existing fixture first. Identity conflicts are held with their reason.
    Nothing is ever removed for being absent from a listing.
    """
    t0 = time.monotonic()
    resolved = run.sync._ingest_observations(
        rows, snapshot, run.counts, create_missing=True, defer_identity_conflicts=True
    )
    run.ingest_seconds += time.monotonic() - t0
    unchanged_held = getattr(run.sync, "_last_unchanged_held", ())
    t1 = time.monotonic()
    for row, fixture_id in resolved:
        if fixture_id is None and row.provider_match_id not in unchanged_held:
            _admit_mapped_season_fallback(run, row, snapshot)
    run.fallback_seconds += time.monotonic() - t1
    run.sync.connection.commit()


def _admit_mapped_season_fallback(
    run: _Run, row: FixtureObservation, snapshot: UUID
) -> UUID | None:
    """Admit a held listing row when its verified mapped competition has a matching season."""
    sync = run.sync
    if not sync.season_calendar_inference:
        return None
    contradictory = sync.connection.execute(
        """SELECT 1 FROM football.native_latest_mapping_decisions
           WHERE provider_code = %s AND provider_match_id = %s AND disposition = 'CONTRADICTORY'""",
        (PROVIDER, row.provider_match_id),
    ).fetchone()
    if contradictory is not None:
        return None
    mapped = sync.connection.execute(
        """SELECT m.competition_id, c.season_label
           FROM football.competition_provider_mappings m
           JOIN football.providers p ON p.id = m.provider_id AND p.code = %s
           JOIN football.product_competitions c ON c.competition_id = m.competition_id
           WHERE m.provider_competition_id = %s
             AND m.provider_competition_scope IN ('', %s)
             AND m.valid_to IS NULL AND m.mapping_confidence = 1
             AND c.metadata_status = 'VERIFIED'
             AND football.product_mapping_trusted('competition', m.id, m.competition_id)""",
        (PROVIDER, row.provider_competition_id, sync._competition_scope(row)),
    ).fetchall()
    if len(mapped) != 1:
        return None
    competition_id, raw_label = mapped[0]
    label = str(raw_label or "").strip()
    year = row.kickoff_at.astimezone(UTC).year
    valid_labels = {str(year - 1), str(year), f"{year - 1}/{year}", f"{year}/{year + 1}"}
    if label not in valid_labels or sync._verified_fixture_near(row, competition_id):
        return None
    sync._release_row_transaction()
    try:
        with sync.connection.transaction():
            acquire_locks(sync.connection, (IDENTITY_ADMISSION_LOCK,))
            fixture_id = sync._create_provider_scoped_fixture(row, snapshot, season_label=label)
            if fixture_id is None:
                return None
            sync._store_observation(row, snapshot, fixture_id)
            updated = sync._update_canonical_fixture(row, fixture_id, snapshot)
            sync._reconcile_retained_members(row, fixture_id, snapshot)
            sync._admit_history(row, fixture_id, snapshot)
            resolve_new_fixtures(sync.connection, (fixture_id,))
    except (Error, ValueError) as error:
        reason = (str(error).splitlines() or [type(error).__name__])[0]
        sync._record_failed_observation(row, snapshot, reason)
        return None
    run.counts.canonical_fixtures_created += 1
    run.counts.matched += 1
    run.counts.unmatched = max(0, run.counts.unmatched - 1)
    run.counts.updated += updated
    return fixture_id


def read_soccerway_listing_evidence(
    sync: OperationalProviderSync, client: SoccerwayClient, day: date
) -> dict[str, object]:
    """Read and retain one day's listing as evidence, admitting nothing.

    For fixture-page integrity actions (Correct Fixture Dates): matches that already
    resolve to one fixture are refreshed, every other match is only observed and waits
    for admin acquisition. Unlike ``acquire_soccerway_fixtures`` it never creates a
    competition, team or fixture.
    """
    run = _Run(sync, client, SyncCounts(), {}, set(), {}, {})
    try:
        _listing(run, day)
    except HistoryDeferred as deferral:
        run.errors["provider"] = f"{deferral} until {deferral.until.isoformat()}"
    return {"acquisition": run.counts.to_dict(), "errors": run.errors}


def acquisition_days(today: date, dates: tuple[date, date] | None = None) -> list[date]:
    """Listing days to acquire, yesterday, today and tomorrow first.

    Unscoped, the rolling window runs from yesterday through the listing's last
    upcoming day; a requested range is clipped to the days the listing serves.
    """
    served = [today + timedelta(days=offset) for offset in range(-DAY_WINDOW, DAY_WINDOW + 1)]
    if dates is None:
        wanted = [day for day in served if day >= today - timedelta(days=1)]
    else:
        wanted = [day for day in served if dates[0] <= day <= dates[1]]
    priority = [today + timedelta(days=offset) for offset in ACQUISITION_PRIORITY_OFFSETS]
    return [day for day in priority if day in wanted] + [d for d in wanted if d not in priority]


def _requested_days(today: date, dates: tuple[date, date] | None) -> list[date]:
    served_days = acquisition_days(today, dates)
    if dates is None:
        return served_days
    span = (dates[1] - dates[0]).days
    extra = [
        dates[0] + timedelta(days=offset)
        for offset in range(max(0, span + 1))
        if dates[0] + timedelta(days=offset) not in served_days
    ]
    return served_days + extra


def acquire_soccerway_fixtures(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    dates: tuple[date, date] | None = None,
    forced: bool = False,
    incremental: bool = False,
) -> dict[str, object]:
    """Populate MatchForge from Soccerway's daily listings on their own.

    Each day's listing is read when due (or when an operator asks), retained,
    and every listed match is admitted through the governed pathway. A day whose
    listing is still fresh is admitted from its retained bytes, so a repeat run
    makes no request and an outage still admits what was already acquired. An
    empty or failed listing changes nothing already held.
    """
    run = _Run(sync, client, SyncCounts(), {}, set(), {}, {}, admit=True)
    days: dict[str, dict[str, object]] = {}
    started = time.monotonic()
    first_visible: float | None = None
    today = datetime.now(UTC).date()
    requested = (
        [today + timedelta(days=offset) for offset in ACQUISITION_PRIORITY_OFFSETS]
        if incremental and dates is None
        else _requested_days(today, dates)
    )
    for day in requested:
        before = _admission_counts(run.counts)
        if run.client.requestable(day):
            try:
                _read_listing(run, day, forced=forced)
            except HistoryDeferred as deferral:
                run.errors["provider"] = f"{deferral} until {deferral.until.isoformat()}"
                break
            source = "LISTING" if day in run.listings else _admit_retained_listing(run, day)
        else:
            retained = _admit_retained_listing(run, day)
            source = "RETAINED" if retained == "RETAINED" else "OUTSIDE_WINDOW"
        after = _admission_counts(run.counts)
        delta = {key: after[key] - before[key] for key in after}
        enumeration_complete = source in {"LISTING", "RETAINED"} and delta["failed"] == 0
        missing = delta["held"] + delta["failed"]
        day_status = "COMPLETE" if enumeration_complete and missing == 0 else "COMPLETED_WITH_GAPS"
        days[day.isoformat()] = {
            "source": source,
            "enumeration_complete": enumeration_complete,
            "missing": missing,
            "status": day_status,
        } | delta
        if first_visible is None and after["admitted"] + after["mapped"] > 0:
            first_visible = time.monotonic() - started
    # Held natives whose fixture another provider admitted since are bound now, so
    # mapping does not depend on which provider listed the match first (#931).
    # For a scoped manual backfill where every listed match was already unchanged,
    # skip system-wide convergence across all providers.
    convergence: dict[str, object]
    conv_started = time.monotonic()
    if (
        dates is not None
        and run.counts.canonical_fixtures_created == 0
        and run.counts.updated == 0
        and run.counts.inserted == 0
    ):
        convergence = {"status": "SKIPPED_UNCHANGED"}
    else:
        try:
            convergence = converge_all_providers(sync.connection, sync.data_root)
        except Error as error:
            # Convergence never fails the listing run; the summary keeps the error.
            sync.connection.rollback()
            convergence = {"error": f"{type(error).__name__}: {error}"[:500]}
    convergence_seconds = time.monotonic() - conv_started
    if run.counts.canonical_fixtures_created or run.counts.updated:
        with sync.connection.transaction():
            reconcile_product_fixtures(sync.connection)
        settle_fixture_identity(sync.connection)
    if run.rejected:
        run.counts.failure_reasons["SOCCERWAY_MATCH_REJECTED"] = len(run.rejected)
    gap_dates = sorted(day for day, info in days.items() if info.get("status") != "COMPLETE")
    overall_status = "COMPLETED" if not gap_dates and not run.errors else "COMPLETED_WITH_GAPS"
    run.hybrid.discovered_by_pathway[PATHWAY_DIRECT_FEED] = run.counts.fetched
    run.hybrid.duration_seconds_by_pathway[PATHWAY_DIRECT_FEED] = run.fetch_seconds
    return {
        "mode": "FIXTURE_ACQUISITION",
        "status": overall_status,
        "recoverable_gap_dates": gap_dates,
        "from_date": dates[0].isoformat() if dates else None,
        "date": dates[1].isoformat() if dates else None,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "timing_seconds": {
            "source_fetch": round(run.fetch_seconds, 3),
            "ingest_resolution": round(run.ingest_seconds, 3),
            "season_fallback": round(run.fallback_seconds, 3),
            "mapping_convergence": round(convergence_seconds, 3),
        },
        "hybrid_acquisition": run.hybrid.to_dict(),
        "seconds_to_first_visible_fixture": (
            None if first_visible is None else round(first_visible, 3)
        ),
        "summary": _admission_counts(run.counts),
        "days": days,
        "acquisition": run.counts.to_dict(),
        "mapping_convergence": convergence,
        "rejected_matches": dict(sorted(run.rejected.items())[:50]),
        "errors": run.errors,
    }


def _admission_counts(counts: SyncCounts) -> dict[str, int]:
    held = counts.unmatched + sum(counts.deferred_reasons.values())
    return {
        "fetched": counts.fetched,
        "admitted": counts.canonical_fixtures_created,
        "updated": counts.updated,
        "mapped": counts.matched,
        "held": held,
        "failed": counts.failed,
        "skipped": counts.skipped,
        "requests": counts.attempted_requests,
    }


def _admit_retained_listing(run: _Run, day: date) -> str:
    """Admit a fresh day's matches from its latest retained listing, without a request."""
    sync = run.sync
    resource = f"fixtures-{day.isoformat()}"
    row = sync.connection.execute(
        """SELECT s.id,s.manifest_path,r.sha256,r.size_bytes,s.acquired_at,r.media_type
           FROM football.source_snapshots s
           JOIN football.providers p ON p.id=s.provider_id AND p.code=%s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
             AND r.provider_path=s.source_identity AND r.sha256=s.manifest_sha256
           WHERE s.source_identity=%s AND s.status='validated'
           ORDER BY s.acquired_at DESC LIMIT 1""",
        (PROVIDER, resource),
    ).fetchone()
    sync.connection.commit()
    if row is None:
        return "NONE"
    snapshot, path, digest, size, acquired, media_type = row
    try:
        with ImmutableFileStore(sync.data_root).path_for(path).open("rb") as source:
            raw = source.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("retained listing checksum differs")
        response = SoccerwayResponse(
            resource, acquired, digest, raw, media_type, (raw.decode("utf-8"),)
        )
        rows = normalize_soccerway_matches(response, run.rejected, requested_day=day)
    except (OSError, ValueError):
        reason = "SOCCERWAY_RETAINED_LISTING_UNREADABLE"
        run.counts.failure_reasons[reason] = run.counts.failure_reasons.get(reason, 0) + 1
        return "UNREADABLE"
    run.counts.fetched += len(rows)
    _admit(run, rows, snapshot)
    return "RETAINED"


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

_MISSING_FINALS = """SELECT f.competition_id,f.kickoff_at
    FROM football.product_result_recovery_candidates c
    JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
    WHERE c.identity_status='VERIFIED'
      AND c.kickoff_at<statement_timestamp()-interval '2 hours'
      AND (%(fixture)s::uuid IS NULL OR c.fixture_id=%(fixture)s)
      AND (%(first)s::timestamptz IS NULL OR c.kickoff_at BETWEEN %(first)s AND %(last)s)"""


def _nearby_competitions(
    sync: OperationalProviderSync,
    competitions: list[str],
    params: dict[str, Any],
) -> list[tuple[str, int]]:
    """Propose routes by exact team name or alias and nearby kickoff."""
    if not competitions:
        return []
    listed = sync.connection.execute(
        """SELECT DISTINCT provider_competition_id,kickoff_at,
                  provider_home_team_name,provider_away_team_name
           FROM football.product_provider_fixture_observations
           WHERE provider_code=%s AND canonical_fixture_id IS NULL
             AND provider_competition_id=ANY(%s)
             AND observed_at>statement_timestamp()-interval '14 days'""",
        (PROVIDER, competitions),
    ).fetchall()
    names: dict[str, set[UUID]] = defaultdict(set)
    for team, name, alias in sync.connection.execute(
        f"""WITH missing AS ({_MISSING_FINALS}),
            teams AS (
                SELECT DISTINCT side.team_id
                FROM (SELECT DISTINCT competition_id FROM missing) w
                JOIN football.product_fixtures f USING (competition_id)
                CROSS JOIN LATERAL (VALUES (f.home_team_id),(f.away_team_id)) side(team_id)
                WHERE f.identity_status='VERIFIED'
            )
            SELECT t.team_id,t.name,a.normalized_name
            FROM teams
            JOIN football.product_teams t USING (team_id)
            LEFT JOIN football.product_team_aliases a USING (team_id)""",
        params,
    ):
        names[normalize_team_name(name)].add(team)
        if alias is not None:
            names[alias].add(team)
    # Name matching first lets the two team/kickoff indexes bound the schedule
    # lookup. A name collision can propose multiple routes; it proves none.
    keys = {
        (competition, kickoff, team)
        for competition, kickoff, home, away in listed
        for name in {normalize_team_name(home), normalize_team_name(away)}
        for team in names.get(name, ())
    }
    if not keys:
        return []
    native_ids, kickoffs, team_ids = map(list, zip(*keys, strict=True))
    rows: list[tuple[str, int]] = sync.connection.execute(
        f"""WITH missing AS ({_MISSING_FINALS}),
            wanted AS (SELECT competition_id,count(*) AS n FROM missing GROUP BY 1)
            SELECT u.provider_competition_id,max(w.n)
            FROM unnest(%(native_ids)s::text[],%(kickoffs)s::timestamptz[],%(teams)s::uuid[])
                AS u(provider_competition_id,kickoff_at,team_id)
            CROSS JOIN LATERAL (
                SELECT competition_id FROM football.product_fixtures f
                WHERE f.home_team_id=u.team_id AND f.identity_status='VERIFIED'
                  AND f.kickoff_at BETWEEN u.kickoff_at-%(window)s AND u.kickoff_at+%(window)s
                UNION
                SELECT competition_id FROM football.product_fixtures f
                WHERE f.away_team_id=u.team_id AND f.identity_status='VERIFIED'
                  AND f.kickoff_at BETWEEN u.kickoff_at-%(window)s AND u.kickoff_at+%(window)s
            ) matches
            JOIN wanted w USING (competition_id)
            GROUP BY u.provider_competition_id""",
        {**params, "native_ids": native_ids, "kickoffs": kickoffs, "teams": team_ids},
    ).fetchall()
    return rows


def _targets(
    sync: OperationalProviderSync,
    fixture_id: UUID | None,
    *,
    include_fresh: bool = False,
    bounds: tuple[datetime, datetime] | None = None,
) -> list[_Target]:
    """Competition routes to read, most missing finals first.

    Admitted competitions come first; an unadmitted competition qualifies when
    one of its recently listed matches meets the kickoff and a team name or alias
    of any verified fixture in a competition with missing finals. Routes come
    from the listings' own competition headers.
    """
    params = {
        "provider": PROVIDER,
        "fixture": fixture_id,
        "window": PAIR_WINDOW,
        "first": bounds[0] if bounds else None,
        "last": bounds[1] if bounds else None,
    }
    # A narrow date window can make PostgreSQL rescan the recovery view once
    # per mapping. Evaluate the candidate set before joining provider mappings.
    admitted = sync.connection.execute(
        f"""WITH missing AS MATERIALIZED ({_MISSING_FINALS})
            SELECT m.provider_competition_id,count(*),min(x.kickoff_at)
            FROM football.competition_provider_mappings m
            JOIN football.providers p ON p.id=m.provider_id AND p.code=%(provider)s
            JOIN missing x ON x.competition_id=m.competition_id
            WHERE m.valid_to IS NULL
              AND football.product_mapping_trusted('competition',m.id,m.competition_id)
            GROUP BY 1""",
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
    ranked: dict[str, tuple[bool, int]] = {
        competition: (True, count) for competition, count, _ in admitted
    }
    oldest = {competition: first for competition, _, first in admitted}
    skip_fresh = not include_fresh and fixture_id is None
    eligible = {
        c: route
        for c, route in routes.items()
        if not skip_fresh or f"competition-results:{route}" not in due
    }
    nearby = _nearby_competitions(sync, list(eligible.keys() - ranked.keys()), params)
    sync.connection.commit()
    ranked.update((c, (False, count)) for c, count in nearby)
    ordered = sorted(ranked, key=lambda c: (not ranked[c][0], -ranked[c][1], c))
    return [_Target(eligible[c], c, oldest.get(c)) for c in ordered if c in eligible]


def _upcoming_listing_days(sync: OperationalProviderSync) -> list[date]:
    today = datetime.now(UTC).date()
    start = datetime.combine(today + timedelta(days=1), day_time.min, UTC)
    end = start + timedelta(days=DAY_WINDOW)
    rows = sync.connection.execute(
        """SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date AS day
           FROM football.product_fixtures f
           WHERE f.kickoff_at >= %s AND f.kickoff_at < %s
             AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','INTERRUPTED','SUSPENDED','POSTPONED')
             AND NOT EXISTS (
                 SELECT 1 FROM football.match_provider_mappings m
                 JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
                 WHERE m.match_id=f.fixture_id AND m.valid_to IS NULL)
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id=f.fixture_id AND r.active
                   AND (r.representative_fixture_id<>r.member_fixture_id
                        OR r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')))
           ORDER BY day""",
        (start, end, PROVIDER),
    ).fetchall()
    sync.connection.commit()
    return [day for (day,) in rows]


def _read_upcoming_listings(
    run: _Run,
    spent: Callable[[], bool],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    after_listing: Callable[[], None],
) -> None:
    pacer = run.sync.pacer
    for day in _upcoming_listing_days(run.sync):
        if spent():
            break
        if run.pace is not None:
            pacer.interval = run.pace.spacing
        before, failed = run.counts.attempted_requests, run.counts.failed
        started = clock() - pacer.waited_seconds
        _read_listing(run, day, forced=False)
        elapsed = clock() - pacer.waited_seconds - started
        _finish_backfill_read(run, f"fixtures-{day.isoformat()}", before, failed, elapsed, sleep)
        after_listing()


def _read_upcoming_schedules(
    run: _Run,
    targets: list[_Target],
    competitions: dict[str, str],
    spent: Callable[[], bool],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    after_route: Callable[[], None],
) -> None:
    for target in (item for item in targets if item.upcoming):
        if spent():
            return
        read = _paced_read(run, target.route, clock, sleep, fixtures=True)
        if read is not None:
            competitions[target.route] = read
        after_route()
    if run.bounds is None and not run.listings and not spent():
        _read_upcoming_listings(run, spent, clock, sleep, after_route)


def _read_within_budget(
    run: _Run,
    targets: list[_Target],
    max_requests: int,
    *,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    yield_to_manual: bool = False,
) -> dict[str, str]:
    """Read due schedules before the current and archived result pages.

    A current season that is still fresh is not read again, but its archived
    seasons are still due on their own schedule.
    """
    competitions: dict[str, str] = {}
    attempted = run.counts.attempted_requests

    def spent() -> bool:
        return _backfill_budget_spent(
            run, max_requests, deadline, clock(), yield_to_manual, attempted
        )

    after_last_turn = attempted
    backlog = due_soccerway_details(run.sync, run.bounds, MAPPING_REPAIR_LIMIT)

    def rich_turn() -> None:
        # A paid schedule or season read gives historical details a turn before
        # the next route. Fresh routes do not trigger another backlog query.
        nonlocal after_last_turn
        if run.counts.attempted_requests > after_last_turn and not spent():
            _read_rich_details(run, spent, limit=1, targets=backlog)
        after_last_turn = run.counts.attempted_requests

    _read_upcoming_schedules(run, targets, competitions, spent, clock, sleep, rich_turn)
    _read_recent_rich_details(run, spent)
    after_last_turn = run.counts.attempted_requests
    total_targets = len(targets)
    for index, target in enumerate(targets, start=1):
        if spent():
            break
        if yield_to_manual or run.bounds is not None:
            run.sync.progress(
                f"Processing {index}/{total_targets} target competitions "
                f"({run.counts.fetched} fixtures, {run.counts.attempted_requests} requests)"
            )
        _read_target(run, target, competitions, clock, sleep, spent, rich_turn)
    if not spent():
        _read_rich_details(run, spent, limit=MAPPING_REPAIR_LIMIT, targets=backlog)
    return competitions


def _read_recent_rich_details(run: _Run, spent: Callable[[], bool]) -> None:
    if run.bounds is None and not spent():
        now = datetime.now(UTC)
        recent = due_soccerway_details(run.sync, (now - timedelta(days=DAY_WINDOW), now), 1)
        _read_rich_details(run, spent, limit=1, targets=recent)


def _read_rich_details(
    run: _Run,
    spent: Callable[[], bool],
    *,
    limit: int,
    targets: Iterator[SoccerwayDetailTarget],
) -> None:
    if run.rich_details.blocked:
        return
    if run.pace is not None:
        run.sync.pacer.interval = run.pace.spacing

    def count_request() -> None:
        run.counts.attempted_requests += 1

    recover_soccerway_details(
        run.sync,
        run.client,
        targets=targets,
        limit=limit,
        spent=spent,
        counts=run.rich_details,
        on_request=count_request,
        historical_freshness=lambda previous: archive_refresh(previous, unchanged=True),
    )


def _read_target(
    run: _Run,
    target: _Target,
    competitions: dict[str, str],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    spent: Callable[[], bool],
    after_season: Callable[[], None],
) -> None:
    native = _read_current_season(run, target, competitions, clock, sleep) or competitions.get(
        target.route
    )
    after_season()
    if native is None or spent():
        return
    for season in _archived_seasons(run, target, native, cap=None):
        if spent():
            return
        if _paced_read(run, season, clock, sleep, archive=True):
            competitions[season] = native
        after_season()


def _backfill_budget_spent(
    run: _Run,
    max_requests: int,
    deadline: float,
    now: float,
    yield_to_manual: bool,
    attempted: int,
) -> bool:
    return (
        run.counts.attempted_requests >= max_requests
        or now >= deadline
        or (run.pace is not None and run.pace.blocker is not None)
        or (
            yield_to_manual
            and run.counts.attempted_requests > attempted
            and _manual_backfill_waiting(run.sync)
        )
    )


def _read_current_season(
    run: _Run,
    target: _Target,
    competitions: dict[str, str],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> str | None:
    read = _paced_read(run, target.route, clock, sleep)
    if read is not None:
        competitions[target.route] = read
    elif run.bounds is not None and target.provider_competition_id is not None:
        # A fresh checkpoint can already hold evidence for this manual range.
        run.read.add(target.provider_competition_id)
    return read or target.provider_competition_id


def _paced_read(
    run: _Run,
    route: str,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    *,
    archive: bool = False,
    fixtures: bool = False,
) -> str | None:
    """One checkpointed season read with the run's adaptive spacing applied."""
    pace, pacer = run.pace, run.sync.pacer
    if pace is not None:
        pacer.interval = pace.spacing
    before, failed = run.counts.attempted_requests, run.counts.failed
    started = clock() - pacer.waited_seconds
    run.last_fetch_seconds = None
    section = "fixtures" if fixtures else "results"
    resource = f"competition-{section}:{route}"
    if archive and _invalidated(run.sync, resource):
        run.counts.failure_reasons["SOCCERWAY_ARCHIVE_INVALIDATED"] = (
            run.counts.failure_reasons.get("SOCCERWAY_ARCHIVE_INVALIDATED", 0) + 1
        )
        read = _read_competition(run, route, forced=True, adaptive=True)
    else:
        read = _read_competition(run, route, forced=False, adaptive=archive, fixtures=fixtures)
    if run.read and run.bounds is None:
        # Finish replay from this route before spending another route's budget.
        run.corroborated.update(_corroborate(run, {route: read} if read else {}))
    # Adapt pacing strictly to provider HTTP fetch latency, never DB contention.
    elapsed = (
        run.last_fetch_seconds
        if run.last_fetch_seconds is not None
        else clock() - pacer.waited_seconds - started
    )
    _finish_backfill_read(run, resource, before, failed, elapsed, sleep)
    return read


def _finish_backfill_read(
    run: _Run,
    resource: str,
    before: int,
    failed: int,
    elapsed: float,
    sleep: Callable[[float], None],
) -> None:
    pace = run.pace
    if pace is None or run.counts.attempted_requests == before:
        return
    if run.counts.failed > failed:
        pace.failed(run.errors.get(resource, ""), sleep)
    else:
        pace.read(run.counts.attempted_requests - before, elapsed)
    run.sync.progress(
        f"Reading Soccerway listings and seasons ({run.counts.fetched} fixtures acquired)"
    )


def _invalidated(sync: OperationalProviderSync, resource: str) -> bool:
    """Whether a result dispute on a fixture this season holds postdates its last read.

    Disputes are few, so the check starts from those recorded since the read and
    follows each to the Soccerway observations of this season's pages.
    """
    row = sync.connection.execute(
        """SELECT EXISTS (
               SELECT 1 FROM football.product_provider_refresh_state r
               JOIN football.product_source_result_conflicts c
                 ON c.detected_at>r.last_success_at
               JOIN football.product_provider_fixture_observations o
                 ON o.canonical_fixture_id=c.canonical_match_id AND o.provider_code=r.provider_code
               JOIN football.source_snapshots s ON s.id=o.source_snapshot_id
               WHERE r.provider_code=%s AND r.resource_name=%s
                 AND r.next_attempt_at>clock_timestamp()
                 AND s.source_identity LIKE r.resource_name || ':%%')""",
        (PROVIDER, resource),
    ).fetchone()
    sync.connection.commit()
    return bool(row and row[0])


def _remaining_scoped_results(run: _Run) -> int | None:
    if run.bounds is None:
        return None
    row = run.sync.connection.execute(
        """SELECT count(*) FROM football.product_result_recovery_candidates
           WHERE identity_status='VERIFIED' AND kickoff_at BETWEEN %s AND %s
             AND kickoff_at<statement_timestamp()-interval '2 hours'""",
        run.bounds,
    ).fetchone()
    run.sync.connection.commit()
    assert row is not None
    return int(row[0])


def _manual_backfill_waiting(sync: OperationalProviderSync) -> bool:
    row = sync.connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.product_sync_runs
           WHERE sync_type='SOCCERWAY_BACKFILL' AND status='QUEUED' AND worker_id IS NULL
             AND parameters->>'soccerway_manual'='true')"""
    ).fetchone()
    sync.connection.commit()
    return bool(row and row[0])


def _backfill_targets(
    sync: OperationalProviderSync, *, bounds: tuple[datetime, datetime] | None = None
) -> list[_Target]:
    """Recovery's targets first, then competitions no recent listing touches.

    History supplies the oldest missing final, which reaches archived seasons.
    A target whose current season is fresh stays, so its archives are reached;
    each season's own checkpoint decides whether it is read.
    """
    history = {
        target.route: target for target in _history_targets(sync, include_fresh=True, bounds=bounds)
    }
    targets = [
        replace(
            target, oldest_missing=target.oldest_missing or history[target.route].oldest_missing
        )
        if target.route in history
        else target
        for target in _targets(sync, None, include_fresh=True, bounds=bounds)
    ]
    known = {target.route for target in targets}
    targets.extend(target for route, target in history.items() if route not in known)
    if bounds is not None:
        return targets
    # Missing finals already covered by recovery keep their route and historical
    # depth. The same request budget also advances fixture-only work.
    queued = {target.route: target for target in _fixture_discovery_targets(sync)}
    for target in [*_catalog_discovery_targets(sync), *targets, *_identity_targets(sync)]:
        if target.route in queued and target.oldest_missing is not None:
            current = queued[target.route]
            oldest = min(current.oldest_missing or target.oldest_missing, target.oldest_missing)
            queued[target.route] = replace(current, oldest_missing=oldest)
        elif target.route not in queued:
            queued[target.route] = target
    return list(queued.values())


def _fixture_discovery_targets(sync: OperationalProviderSync) -> list[_Target]:
    """Known competition routes with unmapped canonical fixtures, independent of their scores."""
    rows = sync.connection.execute(
        """WITH provider AS (
               SELECT id FROM football.providers WHERE code=%(provider)s
           ), mapped AS MATERIALIZED (
               SELECT m.competition_id,m.provider_competition_id
               FROM football.competition_provider_mappings m
               JOIN provider p ON p.id=m.provider_id
               WHERE m.valid_to IS NULL AND m.mapping_confidence=1
                 AND football.product_mapping_trusted('competition',m.id,m.competition_id)
           ), routes AS (
               SELECT DISTINCT ON (native) native,route FROM (
                   SELECT split_part(resource_name,':',2) AS native,
                          split_part(resource_name,':',3) AS route
                   FROM football.product_provider_refresh_state
                   WHERE provider_code=%(provider)s AND resource_name LIKE 'competition-route:%%'
               ) registered
               ORDER BY native,char_length(route),route
           ), gaps AS (
               SELECT m.provider_competition_id,min(f.kickoff_at) AS first,
                      bool_or(f.kickoff_at>=date_trunc('day',statement_timestamp(),'UTC')
                              AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','INTERRUPTED',
                                               'SUSPENDED','POSTPONED')) AS upcoming,
                      min(CASE
                          WHEN f.status IN ('LIVE','HALF_TIME','INTERRUPTED') THEN 1
                          WHEN (f.status = 'SCHEDULED'
                                AND f.kickoff_at < statement_timestamp() - interval '2 hours')
                               OR (f.status = 'FINISHED'
                                   AND (f.home_score IS NULL OR f.away_score IS NULL)) THEN 2
                          WHEN (f.kickoff_at AT TIME ZONE 'UTC')::date
                               = (statement_timestamp() AT TIME ZONE 'UTC')::date THEN 3
                          WHEN (f.kickoff_at AT TIME ZONE 'UTC')::date
                               > (statement_timestamp() AT TIME ZONE 'UTC')::date
                           AND (f.kickoff_at AT TIME ZONE 'UTC')::date
                               <= (statement_timestamp() AT TIME ZONE 'UTC')::date + 3 THEN 4
                          WHEN (f.kickoff_at AT TIME ZONE 'UTC')::date
                               > (statement_timestamp() AT TIME ZONE 'UTC')::date + 3 THEN 5
                          WHEN f.kickoff_at>=statement_timestamp()-interval '30 days' THEN 6
                          WHEN EXISTS (
                              SELECT 1 FROM football.external_prediction_effective ep
                              WHERE ep.effective_fixture_id=f.fixture_id
                          ) THEN 7
                          ELSE 8
                      END) AS priority_tier
               FROM mapped m JOIN football.product_fixtures f USING (competition_id)
               WHERE NOT EXISTS (
                     SELECT 1 FROM football.match_provider_mappings b
                     JOIN provider p ON p.id=b.provider_id
                     WHERE b.match_id=f.fixture_id AND b.valid_to IS NULL)
                 AND NOT EXISTS (
                     SELECT 1 FROM football.fixture_identity_resolutions r
                     WHERE r.member_fixture_id=f.fixture_id AND r.active
                       AND (r.representative_fixture_id<>r.member_fixture_id
                            OR r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')))
               GROUP BY 1
           )
           SELECT r.route,g.provider_competition_id,g.first,g.upcoming
           FROM gaps g JOIN routes r ON r.native=g.provider_competition_id
           LEFT JOIN football.product_provider_refresh_state results
             ON results.provider_code=%(provider)s
            AND results.resource_name='competition-results:'||r.route
           LEFT JOIN football.product_provider_refresh_state fixtures
             ON fixtures.provider_code=%(provider)s
            AND fixtures.resource_name='competition-fixtures:'||r.route
           ORDER BY g.priority_tier ASC,
                    CASE WHEN g.upcoming
                         THEN least(coalesce(results.last_attempt_at,'-infinity'),
                                    coalesce(fixtures.last_attempt_at,'-infinity'))
                         ELSE coalesce(results.last_attempt_at,'-infinity') END,
                    g.first,r.route""",
        {"provider": PROVIDER},
    ).fetchall()
    sync.connection.commit()
    return [_Target(*row) for row in rows]


def _identity_targets(sync: OperationalProviderSync) -> list[_Target]:
    """Soccerway competitions whose archived seasons can prove an unsynced copy (#910).

    A copy no live provider syncs (a season-named import) holds seasons its root
    may never have held, finished or not. The registered Soccerway competition whose
    retained listings name the most of the copy's clubs (distinctive name words, at
    least ``BACKFILL_NAME_OVERLAP`` and half of them) gets the copy's first kickoff
    as its oldest date, so its archived seasons back to it are read; the competition
    redirect plan then aligns the copy with those listings. No mapping is required:
    reading the route is what lets corroboration map it.
    """
    copies = sync.connection.execute(
        """WITH copies AS MATERIALIZED (
               SELECT f.competition_id,min(f.kickoff_at) AS first
               FROM football.product_competitions c
               JOIN football.product_fixtures f USING (competition_id)
               WHERE c.metadata_status='VERIFIED' AND f.identity_status='VERIFIED'
                 AND NOT EXISTS (
                     SELECT 1 FROM football.competition_identity_redirects r
                     WHERE r.reversed_at IS NULL AND r.competition_id=c.competition_id)
                 AND NOT EXISTS (
                     SELECT 1 FROM football.competition_provider_mappings m
                     JOIN football.providers p ON p.id=m.provider_id
                     WHERE m.competition_id=c.competition_id AND m.valid_to IS NULL
                       AND p.code=ANY(%(sync)s))
               GROUP BY 1)
           SELECT x.name,COALESCE(x.geographic_scope,x.country,''),c.first,
                  -- Each club's name and known aliases, one entry per club.
                  ARRAY(SELECT concat_ws(' ',t.name,(SELECT string_agg(a.normalized_name,' ')
                                     FROM football.product_team_aliases a
                                     WHERE a.team_id=t.team_id))
                        FROM (SELECT DISTINCT s.team_id FROM football.product_fixtures f
                              CROSS JOIN LATERAL (VALUES (f.home_team_id),(f.away_team_id))
                                  s(team_id)
                              WHERE f.competition_id=c.competition_id) teams
                        JOIN football.product_teams t USING (team_id))
           FROM copies c JOIN football.product_competitions x USING (competition_id)""",
        {"sync": list(SYNC_PROVIDERS)},
    ).fetchall()
    if not copies:
        sync.connection.commit()
        return []
    listed = sync.connection.execute(
        """WITH routes AS (
               SELECT DISTINCT ON (native) native,route FROM (
                   SELECT split_part(resource_name,':',2) AS native,
                          split_part(resource_name,':',3) AS route
                   FROM football.product_provider_refresh_state
                   WHERE provider_code=%(provider)s AND resource_name LIKE 'competition-route:%%'
               ) registered
               ORDER BY native,char_length(route),route)
           -- One pass over the retained listings, not one per competition.
           SELECT r.native,r.route,l.names
           FROM routes r JOIN (
               SELECT o.provider_competition_id AS native,
                      array_agg(DISTINCT o.provider_home_team_name) AS names
               FROM football.product_provider_fixture_observations o
               WHERE o.provider_code=%(provider)s
               GROUP BY 1) l USING (native)""",
        {"provider": PROVIDER},
    ).fetchall()
    sync.connection.commit()
    # Each listed club once, indexed by its distinctive words.
    clubs: dict[str, set[tuple[str, str, frozenset[str]]]] = defaultdict(set)
    for native, route, names in listed:
        for club in map(name_tokens, names):
            for word in club:
                if not word.startswith("#"):
                    clubs[word].add((native, route, club))
    by_country: dict[str, list[tuple[str, CompetitionNameKey]]] = defaultdict(list)
    natives = {}
    for native, route, _names in listed:
        country, _, label = route.partition("/")
        by_country[country].append((route, competition_name_key(label.replace("-", " "))))
        natives[route] = native
    oldest: dict[tuple[str, str], datetime] = {}
    for name, scope, first, names in copies:
        # A route named like the copy wins over one merely sharing more clubs (a
        # cup lists every league club); club overlap alone covers misnamed copies.
        named = _catalog_routes(by_country, name, scope, ())
        for route, native in _best_listings(names, clubs, {natives[r] for r in named}):
            oldest[(route, native)] = min(oldest.get((route, native), first), first)
    return [
        _Target(route, native, first)
        for (route, native), first in sorted(oldest.items(), key=lambda item: (item[1], item[0]))
    ]


def _best_listings(
    names: Sequence[str],
    clubs: Mapping[str, set[tuple[str, str, frozenset[str]]]],
    named: set[str],
) -> list[tuple[str, str]]:
    """``(route, native)`` of the Soccerway competitions to read for these clubs:
    those in ``named`` listing at least ``BACKFILL_NAME_OVERLAP`` of them, else
    those listing the most, when that is at least half of them."""
    teams = [club for club in map(name_tokens, names) if any(not w.startswith("#") for w in club)]
    score: Counter[tuple[str, str]] = Counter()
    for team in teams:
        score.update(
            {
                (route, native)
                for word in team
                for native, route, club in clubs.get(word, ())
                if clubs_agree(team, club)
            }
        )
    preferred = [key for key, n in score.items() if key[1] in named and n >= BACKFILL_NAME_OVERLAP]
    if preferred:
        return preferred
    best = max(score.values(), default=0)
    if best < max(BACKFILL_NAME_OVERLAP, (len(teams) + 1) // 2):
        return []
    return [key for key, n in score.items() if n == best]


def _catalog_discovery_targets(sync: OperationalProviderSync) -> list[_Target]:
    """Catalog routes for competitions no trusted Soccerway mapping covers yet.

    A route names its competition by country (or continent) and an English name
    without accents. A competition matches when one of its names agrees with the
    route's (``names_agree``): its own name or any name another provider lists it
    under (sponsor and historical names), each read without season labels,
    "Country:" prefixes, a leading country or its adjective, and confederation
    prefixes. International competitions match continental routes. A name may
    also carry its country ("CZECH REPUBLIC: Chance Liga"), which corrects a wrong
    country such as ``World``. Exactly one route must match: no guess picks
    between two, and reading the route only proposes evidence corroboration admits.
    """
    competitions = sync.connection.execute(
        """SELECT c.competition_id,c.name,COALESCE(c.geographic_scope,c.country,''),
                  -- Names other providers list it under: mapped or aligned to it.
                  ARRAY(SELECT v.alias_name FROM football.canonical_competition_aliases v
                        WHERE v.active AND v.provider_code IS NULL
                          AND football.product_competition_root(v.competition_id)=c.competition_id
                        UNION
                        SELECT DISTINCT a.provider_competition_name
                        FROM football.product_provider_competition_alignments a
                        WHERE a.provider_competition_name<>''
                          AND (a.candidate_competition_id=c.competition_id
                               OR EXISTS (
                                   SELECT 1 FROM football.competition_provider_mappings m
                                   JOIN football.providers p ON p.id=m.provider_id
                                   WHERE m.competition_id=c.competition_id
                                     AND m.valid_to IS NULL AND p.code=a.provider_code
                                     AND m.provider_competition_id=a.provider_competition_id))),
                  min(f.kickoff_at),
                  bool_or(f.kickoff_at>=date_trunc('day',statement_timestamp(),'UTC')
                          AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','INTERRUPTED',
                                           'SUSPENDED','POSTPONED'))
           FROM football.product_competitions c
           JOIN football.product_fixtures f USING (competition_id)
           WHERE c.metadata_status='VERIFIED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.competition_provider_mappings m
                 JOIN football.providers p ON p.id=m.provider_id AND p.code=%(provider)s
                 WHERE m.competition_id=c.competition_id AND m.valid_to IS NULL
                   AND football.product_mapping_trusted('competition',m.id,c.competition_id))
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id=f.fixture_id AND r.active
                   AND r.representative_fixture_id<>f.fixture_id)
           GROUP BY c.competition_id""",
        {"provider": PROVIDER},
    ).fetchall()
    routes = sync.connection.execute(
        """WITH registered AS (
               SELECT split_part(resource_name,':',3) AS route,
                      min(split_part(resource_name,':',2)) AS native
               FROM football.product_provider_refresh_state
               WHERE provider_code=%(provider)s AND resource_name LIKE 'competition-route:%%'
               GROUP BY 1 HAVING count(*)=1)
           SELECT catalog.route,registered.native,results.last_attempt_at
           FROM (SELECT split_part(resource_name,':',2) AS route
                 FROM football.product_provider_refresh_state
                 WHERE provider_code=%(provider)s
                   AND resource_name LIKE 'competition-catalog-route:%%') catalog
           LEFT JOIN registered USING (route)
           LEFT JOIN football.product_provider_refresh_state results
             ON results.provider_code=%(provider)s
            AND results.resource_name='competition-results:'||catalog.route""",
        {"provider": PROVIDER},
    ).fetchall()
    sync.connection.commit()
    by_country: dict[str, list[tuple[str, CompetitionNameKey]]] = defaultdict(list)
    state = {}
    for route, native, attempted in routes:
        country, _, name = route.partition("/")
        by_country[country].append((route, competition_name_key(name.replace("-", " "))))
        state[route] = (native, attempted)
    found: dict[str, tuple[datetime, bool]] = {}
    for _competition, name, scope, aliases, first, upcoming in competitions:
        matched = _catalog_routes(by_country, name, scope, aliases)
        if len(matched) != 1:
            continue
        (route,) = matched
        oldest, live = found.get(route, (first, False))
        found[route] = (min(oldest, first), live or bool(upcoming))
    never = datetime.min.replace(tzinfo=UTC)
    ordered = sorted(
        found.items(),
        key=lambda item: (
            state[item[0]][1] is not None,
            state[item[0]][1] or never,
            item[1][0],
            item[0],
        ),
    )
    return [
        _Target(route, state[route][0], first, upcoming) for route, (first, upcoming) in ordered
    ]


def _catalog_routes(
    by_country: Mapping[str, list[tuple[str, CompetitionNameKey]]],
    name: str,
    scope: str,
    aliases: Sequence[str],
) -> set[str]:
    """Catalog routes one of a competition's names agrees with (see above)."""
    countries = {country_slug(scope)}
    for alias in aliases:
        prefix, separator, _ = alias.partition(": ")
        if separator:
            countries.add(country_slug(prefix))
    if "" in countries:
        countries.discard("")
        countries.update(CONTINENTS)
    matched = set()
    for country in countries:
        keys = set().union(*(competition_name_variants(text, country) for text in (name, *aliases)))
        for route, route_key in by_country.get(country, ()):
            if any(names_agree(key, route_key) for key in keys):
                matched.add(route)
    return matched


def _history_targets(
    sync: OperationalProviderSync,
    *,
    include_fresh: bool = False,
    bounds: tuple[datetime, datetime] | None = None,
) -> list[_Target]:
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
                 AND c.kickoff_at<statement_timestamp()-interval '2 hours'
                 AND (%s::timestamptz IS NULL OR c.kickoff_at BETWEEN %s AND %s)),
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
                 FROM missing GROUP BY 1) m""",
        (bounds[0], *bounds) if bounds else (None, None, None),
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
        if include_fresh or f"competition-results:{routes[competition]}" not in due
    ]
