"""Soccerway as a primary live-score provider (``SOCCERWAY_LIVE``, #505).

Soccerway, FotMob and PitchAPI are independent live providers. In ``primary``
mode (the default) Soccerway polls every verified open fixture with one exact
Soccerway match, whatever FotMob and PitchAPI report. ``fallback`` mode keeps
the earlier behaviour: a match is polled only while neither FotMob nor PitchAPI
covers its fixture (unbound, not fetched within ``fallback_after``, or not
reporting play some minutes after kickoff).

A run is a supervised session, not a fixed window. It reads the daily listing of
each target's day periodically (rows may be served from a CDN cache up to
about 150 seconds old), then polls the change feed (``r_1_1``, uncached, about
280 seconds of changes). Because the change window is longer than the listing's
cache age, the listing plus every later change is the match's current state. The
session re-reads its targets every ``retarget_every``, so fixtures that kick off,
reach extra time or penalties while it runs are picked up and finished ones
dropped. It ends when no target is left, after ``seconds``, or after repeated
failures; the next scheduled run (one lane, one session) reacquires the state.
If the change feed could not be read for longer than it retains changes, the
merged state may have missed one, so the listing is read again before anything
more is observed.

Observations go through the shared owner (``OperationalProviderSync``): identity
resolution, then the cross-provider resolver (``live_update_order``) against
FotMob's and PitchAPI's evidence and the canonical lifecycle rules. Soccerway's
own clock (``AR``) is the source time, so a stale or unordered Soccerway row never
overwrites newer evidence, and a final is observed only with its stated score.

This lane is independent of result recovery and historical backfill. All
three honor the provider's shared Retry-After deadline.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from statistics import quantiles
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg import Connection, Error

from football.product.history_requests import HistoryDeferred
from football.product.operational_support import SyncCounts
from football.product.soccerway_discovery import record_discovery
from football.product.soccerway_recovery import register_soccerway_routes
from football.providers.base import ProviderFetchError
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway import (
    LiveMatch,
    SoccerwayClient,
    SoccerwayResponse,
    apply_live_changes,
    listing_matches,
    live_observation,
    normalize_soccerway_matches,
)
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync

PROVIDER = "soccerway"
LIVE_MODES = ("primary", "fallback")
LIVE_WINDOW_BEFORE_KICKOFF = timedelta(minutes=5)
LIVE_WINDOW_AFTER_KICKOFF = timedelta(minutes=150)
# A fixture still in play (extra time, penalties, a long interruption) stays a
# target this long after kickoff.
IN_PLAY_LIMIT_AFTER_KICKOFF = timedelta(hours=4)
# Fallback mode only: FotMob runs every operational cycle (120 s), so a state not
# fetched for longer than one cycle plus margin is stale.
DEFAULT_FALLBACK_AFTER = timedelta(seconds=150)
PREFERRED_START_GRACE = timedelta(minutes=3)
# One session lasts at most this long; the lane lease and the next scheduled run
# continue the coverage.
DEFAULT_RUN_SECONDS = 3300
MAX_RUN_SECONDS = 3600
DEFAULT_POLL_INTERVAL = 15.0
# Before any target has kicked off, the change feed is polled less often.
IDLE_POLL_INTERVAL = 60.0
RETARGET_EVERY = timedelta(seconds=60)
LISTING_REFRESH_EVERY = timedelta(minutes=2)
MAX_OBSERVATION_ATTEMPTS = 4
# Measured on 23 November 2026: a change stays about 280 s in the feed. A gap
# longer than this margin may have lost one, so the listing is read again.
CHANGE_FEED_RETENTION = timedelta(seconds=240)
MAX_CONSECUTIVE_FAILURES = 8
# Change polls run on a fixed start-to-start schedule. Identity reconciliation
# and discovery run only in the slack before the next poll (#1162); after this
# long without slack they run once anyway so they are never starved.
HOUSEKEEPING_MIN_SLACK = 3.0
MAX_HOUSEKEEPING_DEFERRAL = timedelta(minutes=5)
# Fixtures bound from the live listing per discovery pass, earliest kickoff first.
# Unbound fixtures stay due and the next pass continues with them.
MAX_DISCOVERY_FIXTURES = 8
# A session whose observed p95 poll interval exceeds its configured interval by
# more than this factor (plus the request allowance) reports a cadence breach.
CADENCE_TOLERANCE = 1.5
CADENCE_ALLOWANCE_SECONDS = 5.0
MAX_FAILURE_INTERVAL = 120.0
_OPEN = ("SCHEDULED", "LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED")
_IN_PLAY = ("LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED")
_PLAYING = (*_IN_PLAY, "FINISHED")


@dataclass(frozen=True, slots=True)
class LiveTarget:
    provider_match_id: str
    fixture_id: Any
    kickoff_at: datetime
    # Why FotMob and PitchAPI do not cover this match now; None when one does.
    fallback_reason: str | None
    competition_id: Any = None


@dataclass(slots=True)
class LiveCounts:
    mode: str = "primary"
    targets: int = 0
    polled_targets: int = 0
    discovery_candidates: int = 0
    newly_mapped: int = 0
    identity_reconciled: int = 0
    identity_scores_published: int = 0
    skipped_preferred_fresh: int = 0
    fallback_reasons: dict[str, int] = field(default_factory=dict)
    retargets: int = 0
    listing_requests: int = 0
    listing_rereads: int = 0
    change_requests: int = 0
    failed_requests: int = 0
    changes_seen: int = 0
    observations: int = 0
    canonical_updates: int = 0
    held_finals: int = 0
    confirmed: int = 0
    covered_fixtures: set[str] = field(default_factory=set)
    mapped_competitions: set[str] = field(default_factory=set)
    change_lags: list[int] = field(default_factory=list)
    # Start-to-start seconds between change polls and the interval each one targeted.
    poll_intervals: list[float] = field(default_factory=list)
    target_intervals: list[float] = field(default_factory=list)
    step_seconds: dict[str, float] = field(default_factory=dict)
    step_max_seconds: dict[str, float] = field(default_factory=dict)
    housekeeping_deferred: int = 0
    session_seconds: float = 0.0
    ended: str = "NO_TARGETS"
    errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        lags = sorted(self.change_lags)
        return {
            "mode": self.mode,
            "targets": self.targets,
            "polled_targets": self.polled_targets,
            "discovery_candidates": self.discovery_candidates,
            "newly_mapped": self.newly_mapped,
            "identity_reconciled": self.identity_reconciled,
            "identity_scores_published": self.identity_scores_published,
            "skipped_preferred_fresh": self.skipped_preferred_fresh,
            "fallback_reasons": dict(sorted(self.fallback_reasons.items())),
            "retargets": self.retargets,
            "listing_requests": self.listing_requests,
            "listing_rereads": self.listing_rereads,
            "change_requests": self.change_requests,
            "failed_requests": self.failed_requests,
            "changes_seen": self.changes_seen,
            "observations": self.observations,
            "canonical_updates": self.canonical_updates,
            "held_finals": self.held_finals,
            "confirmed_states": self.confirmed,
            "covered_fixtures": len(self.covered_fixtures),
            "mapped_competitions": len(self.mapped_competitions),
            "max_change_lag_seconds": lags[-1] if lags else None,
            "change_lag_p50_seconds": _percentile(lags, 50),
            "change_lag_p95_seconds": _percentile(lags, 95),
            **self._cadence(),
            "session_seconds": round(self.session_seconds, 1),
            "ended": self.ended,
            "errors": dict(sorted(self.errors.items())),
        }

    def timed(self, step: str, seconds: float) -> None:
        self.step_seconds[step] = self.step_seconds.get(step, 0.0) + seconds
        self.step_max_seconds[step] = max(self.step_max_seconds.get(step, 0.0), seconds)

    def _cadence(self) -> dict[str, object]:
        intervals = sorted(round(value) for value in self.poll_intervals)
        p95 = _percentile(intervals, 95)
        target = max(self.target_intervals, default=None)
        breach = (
            p95 is not None
            and target is not None
            and p95 > target * CADENCE_TOLERANCE + CADENCE_ALLOWANCE_SECONDS
        )
        return {
            "poll_interval_target_seconds": target,
            "poll_interval_p50_seconds": _percentile(intervals, 50),
            "poll_interval_p95_seconds": p95,
            "poll_interval_max_seconds": intervals[-1] if intervals else None,
            "cadence_breach": breach,
            "housekeeping_deferred": self.housekeeping_deferred,
            "step_seconds": {k: round(v, 1) for k, v in sorted(self.step_seconds.items())},
            "step_max_seconds": {k: round(v, 1) for k, v in sorted(self.step_max_seconds.items())},
        }


def _percentile(values: list[int], percent: int) -> int | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return round(quantiles(values, n=100, method="inclusive")[percent - 1])


def live_targets(
    connection: Any, now: datetime, *, fallback_after: timedelta = DEFAULT_FALLBACK_AFTER
) -> list[LiveTarget]:
    """Verified open fixtures in the live window with one exact Soccerway match.

    A fixture is in the window from shortly before kickoff to 150 minutes after,
    or for up to four hours while MatchForge holds it in play. Each target carries
    why the preferred providers do not cover it, or None.
    """
    rows = connection.execute(
        """WITH mapped AS (
               SELECT m.provider_match_id,f.fixture_id,f.kickoff_at,f.competition_id,
                      count(*) OVER (PARTITION BY f.fixture_id) AS bindings
               FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
               JOIN football.product_effective_fixtures f ON f.fixture_id=m.match_id
               WHERE m.valid_to IS NULL AND m.mapping_confidence=1
                 AND f.identity_status='VERIFIED' AND f.status=ANY(%(open)s)
                 AND (f.kickoff_at BETWEEN %(earliest)s AND %(latest)s
                      OR (f.status=ANY(%(in_play)s)
                          AND f.kickoff_at BETWEEN %(in_play_earliest)s AND %(latest)s))
                 AND NOT EXISTS (
                     SELECT 1 FROM football.fixture_identity_resolutions r
                     WHERE r.member_fixture_id=f.fixture_id AND r.active
                       AND r.representative_fixture_id<>r.member_fixture_id))
           SELECT x.provider_match_id,x.fixture_id,x.kickoff_at,
                  CASE WHEN preferred.last_fetched_at IS NULL THEN 'PREFERRED_UNBOUND'
                       WHEN preferred.last_fetched_at<%(stale_before)s THEN 'PREFERRED_STALE'
                       WHEN x.kickoff_at<=%(started_before)s
                        AND NOT preferred.playing THEN 'PREFERRED_NOT_PLAYING_AFTER_KICKOFF'
                  END, x.competition_id
           FROM mapped x
           LEFT JOIN LATERAL (
               SELECT max(o.last_fetched_at) AS last_fetched_at,
                      bool_or(o.canonical_status=ANY(%(playing)s)) AS playing
               FROM football.product_provider_fixture_observations o
               WHERE o.provider_code IN ('fotmob','pitchapi')
                 AND o.canonical_fixture_id=x.fixture_id
                 AND o.last_fetched_at>=%(stale_before)s - interval '1 hour'
           ) preferred ON true
           WHERE x.bindings=1
           ORDER BY 4 NULLS LAST,x.kickoff_at,x.provider_match_id""",
        {
            "open": list(_OPEN),
            "in_play": list(_IN_PLAY),
            "playing": list(_PLAYING),
            "earliest": now - LIVE_WINDOW_AFTER_KICKOFF,
            "in_play_earliest": now - IN_PLAY_LIMIT_AFTER_KICKOFF,
            "latest": now + LIVE_WINDOW_BEFORE_KICKOFF,
            "stale_before": now - fallback_after,
            "started_before": now - PREFERRED_START_GRACE,
        },
    ).fetchall()
    connection.commit()
    return [LiveTarget(*row) for row in rows]


@dataclass(slots=True)
class _LiveOffer:
    row: PitchApiFixture
    response: SoccerwayResponse
    resource: str
    attempts: int = 0


@dataclass(slots=True)
class _Session:
    """What one run knows: merged match states and when the feed last answered."""

    sync: OperationalProviderSync
    client: SoccerwayClient
    counts: LiveCounts
    mode: str
    fallback_after: timedelta
    dates: tuple[date, date] | None = None
    polled: dict[str, LiveTarget] = field(default_factory=dict)
    matches: dict[str, LiveMatch] = field(default_factory=dict)
    listed: dict[date, SoccerwayResponse] = field(default_factory=dict)
    listing_attempts: dict[date, datetime] = field(default_factory=dict)
    listing_coverage: dict[date, set[str]] = field(default_factory=dict)
    pending: dict[str, _LiveOffer] = field(default_factory=dict)
    discovered: set[UUID] = field(default_factory=set)
    # Matches whose listing row is offered with the next change poll.
    unobserved: set[str] = field(default_factory=set)
    # Matches whose newest state was not retained (held final, rejected, failed).
    unretained: set[str] = field(default_factory=set)
    unclocked_at: dict[str, datetime] = field(default_factory=dict)
    last_change_at: datetime | None = None
    failures: int = 0
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    # Housekeeping should finish by this time so the next change poll starts on schedule.
    deadline: datetime | None = None
    housekeeping_at: datetime | None = None

    def timed(self, step: str, started: datetime) -> None:
        self.counts.timed(step, (self.clock() - started).total_seconds())

    def has_slack(self) -> bool:
        if self.deadline is None:
            return True
        return (self.deadline - self.clock()).total_seconds() >= HOUSEKEEPING_MIN_SLACK


def run_soccerway_live(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    mode: str = "primary",
    dates: tuple[date, date] | None = None,
    fallback_after: timedelta = DEFAULT_FALLBACK_AFTER,
    seconds: float = DEFAULT_RUN_SECONDS,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    idle_interval: float = IDLE_POLL_INTERVAL,
    retarget_every: timedelta = RETARGET_EVERY,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """One supervised live session. Requests nothing when no fixture needs Soccerway."""
    if mode not in LIVE_MODES:
        raise ValueError("Soccerway live mode must be primary or fallback")
    counts = LiveCounts(mode=mode)
    session = _Session(sync, client, counts, mode, fallback_after, dates, clock=clock)
    sync.progress("Selecting fixtures in the current live window")
    start = clock()
    if dates is not None and not (
        (start - IN_PLAY_LIMIT_AFTER_KICKOFF).astimezone(UTC).date()
        <= dates[0]
        <= dates[1]
        <= (start + LIVE_WINDOW_BEFORE_KICKOFF).astimezone(UTC).date()
    ):
        raise ValueError(
            "dates must fall in the current live window (UTC). "
            "Use historical backfill for older dates."
        )
    retarget_at = start + retarget_every
    last_poll: datetime | None = None
    with suppress(HistoryDeferred):
        live = _retarget(session, start)
        while live:
            _reread_after_feed_gap(session, clock())
            polled_at = clock()
            if last_poll is not None:
                counts.poll_intervals.append((polled_at - last_poll).total_seconds())
            last_poll = polled_at
            _poll_changes(session, polled_at)
            session.timed("change_poll", polled_at)
            if session.failures >= MAX_CONSECUTIVE_FAILURES:
                counts.ended = "SOCCERWAY_LIVE_FAILING"
                break
            interval = _interval(session, clock(), poll_interval, idle_interval)
            counts.target_intervals.append(interval)
            # The next poll is due one interval after this one started, however long
            # the poll and its writes took; housekeeping fits in what remains.
            session.deadline = polled_at + timedelta(seconds=interval)
            if (session.deadline - start).total_seconds() > seconds:
                counts.ended = "SESSION_LIMIT"
                break
            if session.deadline >= retarget_at:
                # Retarget on its own schedule inside this interval, after the poll,
                # so its work uses the slack instead of delaying the next poll.
                wait = (retarget_at - clock()).total_seconds()
                if wait > 0:
                    sleep(wait)
                now = clock()
                retarget_at = now + retarget_every
                live = _retarget(session, now)
            slack = (session.deadline - clock()).total_seconds()
            if live and slack > 0:
                sleep(slack)
    counts.session_seconds = (clock() - start).total_seconds()
    polled = session.polled.keys()
    covered = set().union(*session.listing_coverage.values())
    remaining = (polled - covered) | (
        polled & (session.unobserved | session.unretained | session.unclocked_at.keys())
    )
    return {**counts.to_dict(), "remaining_fixtures": len(remaining)}


def _reread_after_feed_gap(session: _Session, now: datetime) -> None:
    """Read the listings again when the feed may have dropped a change while unreachable."""
    if not session.last_change_at or now - session.last_change_at <= CHANGE_FEED_RETENTION:
        return
    session.counts.listing_rereads += 1
    session.listed.clear()
    session.listing_attempts.clear()
    session.listing_coverage.clear()
    session.matches.clear()
    session.unobserved.clear()
    session.last_change_at = None
    started = session.clock()
    _read_listings(session, now)
    session.timed("feed_gap_listing", started)


def _reconcile_live_identities(session: _Session, now: datetime) -> None:
    """Bounded urgent identity reconciliation before selecting live targets."""
    from football.product.fixture_requalification import reconcile_urgent_identities

    try:
        outcome = reconcile_urgent_identities(
            session.sync.connection,
            now=now,
            budget=_budget(session, timedelta(seconds=5)),
            max_fixtures=32,
            max_merges=4,
        )
    except Exception as error:
        session.sync.connection.rollback()
        session.counts.errors["live_identity"] = f"{type(error).__name__}: {error}"[:200]
        return
    session.counts.identity_reconciled += outcome["requalified"]
    session.counts.identity_scores_published += outcome["scores_published"]


def _budget(session: _Session, limit: timedelta) -> timedelta:
    """At most limit, and no more than the slack left before the next poll."""
    if session.deadline is None:
        return limit
    slack = session.deadline - session.clock() - timedelta(seconds=HOUSEKEEPING_MIN_SLACK)
    return max(timedelta(seconds=1), min(limit, slack))


def _retarget(session: _Session, now: datetime) -> bool:
    """Refresh the targets and read listings for new ones; False ends the session."""
    counts = session.counts
    counts.retargets += 1
    overdue = (
        session.housekeeping_at is not None
        and now - session.housekeeping_at >= MAX_HOUSEKEEPING_DEFERRAL
    )
    if session.has_slack() or overdue:
        session.housekeeping_at = now
        started = session.clock()
        _reconcile_live_identities(session, now)
        session.timed("identity_reconciliation", started)
        started = session.clock()
        _discover_live_fixtures(session, now)
        session.timed("discovery", started)
    else:
        counts.housekeeping_deferred += 1
        if session.housekeeping_at is None:
            session.housekeeping_at = now
    started = session.clock()
    targets = live_targets(session.sync.connection, now, fallback_after=session.fallback_after)
    session.timed("targets", started)
    if session.dates is not None:
        first, last = session.dates
        targets = [
            target
            for target in targets
            if first <= target.kickoff_at.astimezone(UTC).date() <= last
        ]
    polled = _select(counts, targets, session.mode)
    if not polled:
        counts.ended = "NO_TARGETS"
        return False
    new = set(polled) - set(session.polled)
    if set(polled) != set(session.polled):
        session.sync.progress(f"Polling {len(polled)} Soccerway fixtures")
    session.polled = polled
    session.unclocked_at = {
        match: at for match, at in session.unclocked_at.items() if match in polled
    }
    session.pending = {match: offer for match, offer in session.pending.items() if match in polled}
    counts.mapped_competitions.update(
        str(target.competition_id)
        for target in polled.values()
        if target.competition_id is not None
    )
    for match in new - set(session.matches):
        # A newly mapped match the earlier listing did not name: read its day again.
        day = polled[match].kickoff_at.astimezone(UTC).date()
        if session.listing_attempts.get(day) != now:
            session.listing_attempts.pop(day, None)
    started = session.clock()
    listing_failed = _read_listings(session, now)
    session.timed("listings", started)
    session.unobserved |= new & set(session.matches)
    if any(match in session.matches for match in polled):
        return True
    if listing_failed:
        counts.ended = "LISTING_UNAVAILABLE"
    else:
        counts.errors["listing"] = "SOCCERWAY_LIVE_TARGETS_NOT_LISTED"
        counts.ended = "TARGETS_NOT_LISTED"
    return False


def _unmapped_live_fixtures(
    connection: Connection[Any], now: datetime
) -> list[tuple[UUID, datetime]]:
    rows = connection.execute(
        """SELECT f.fixture_id,f.kickoff_at
           FROM football.product_fixtures f
           LEFT JOIN football.product_soccerway_fixture_discovery d USING (fixture_id)
           WHERE f.identity_status='VERIFIED' AND f.status=ANY(%(open)s)
             AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=%(now)s
                  OR d.kickoff_at<>f.kickoff_at OR d.reason='CANONICAL_HISTORY_COLLISION')
             AND f.kickoff_at BETWEEN %(in_play_earliest)s AND %(latest)s
             AND (f.kickoff_at>=%(earliest)s OR f.status=ANY(%(in_play)s))
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id=f.fixture_id AND r.active
                   AND (r.representative_fixture_id<>r.member_fixture_id
                        OR r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')))
             AND NOT EXISTS (
                 SELECT 1 FROM football.match_provider_mappings m
                 JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
                 WHERE m.match_id=f.fixture_id AND m.valid_to IS NULL)""",
        {
            "open": list(_OPEN),
            "now": now,
            "in_play": list(_IN_PLAY),
            "earliest": now - LIVE_WINDOW_AFTER_KICKOFF,
            "in_play_earliest": now - IN_PLAY_LIMIT_AFTER_KICKOFF,
            "latest": now + LIVE_WINDOW_BEFORE_KICKOFF,
        },
    ).fetchall()
    connection.commit()
    return rows


def _discover_live_fixtures(session: _Session, now: datetime) -> None:
    by_day: dict[date, dict[UUID, datetime]] = defaultdict(dict)
    since = now - CHANGE_FEED_RETENTION
    due = sorted(
        _unmapped_live_fixtures(session.sync.connection, now), key=lambda item: (item[1], item[0])
    )
    for fixture_id, kickoff in due:
        day = kickoff.astimezone(UTC).date()
        if session.dates is not None and not session.dates[0] <= day <= session.dates[1]:
            continue
        if sum(map(len, by_day.values())) >= MAX_DISCOVERY_FIXTURES:
            # The rest stay due and are taken by the next pass.
            break
        by_day[day][fixture_id] = kickoff
    for index, (day, fixtures) in enumerate(sorted(by_day.items())):
        if index and not session.has_slack():
            # Keep the next change poll on schedule; later days stay due.
            break
        response = session.listed.get(day)
        if response is None or response.fetched_at < since:
            response = _read_live_listing(session, day, now)
        reason = (
            "LISTING_UNAVAILABLE"
            if response is None
            else None
            if _bind_live_listings(session, day, response, fixtures, now)
            else "LISTING_PROCESSING_FAILED"
        )
        if reason is not None:
            with session.sync.connection.transaction():
                record_discovery(
                    session.sync.connection,
                    now,
                    [(fixture, kickoff, reason, []) for fixture, kickoff in fixtures.items()],
                    None,
                    CHANGE_FEED_RETENTION,
                )
        session.discovered.update(fixtures)
        session.counts.discovery_candidates = len(session.discovered)


def _bind_live_listings(
    session: _Session,
    day: date,
    response: SoccerwayResponse,
    fixtures: dict[UUID, datetime],
    now: datetime,
) -> bool:
    """Bind unique, verified identities while the original listing is still available."""
    sync = session.sync
    rejected: dict[str, str] = {}
    rows = normalize_soccerway_matches(response, rejected, requested_day=day)
    near = [
        row
        for row in rows
        if any(
            abs(row.kickoff_at - kickoff) <= sync.kickoff_tolerance for kickoff in fixtures.values()
        )
    ]
    try:
        with sync.connection.transaction():
            acquire_locks(sync.connection, (IDENTITY_ADMISSION_LOCK,))
            snapshot = sync._record_response(f"live-discovery:{day.isoformat()}", response)
            register_soccerway_routes(sync, response)
            unbound = _still_unmapped(session, fixtures)
            candidates: dict[UUID, list[PitchApiFixture]] = defaultdict(list)
            for row in near:
                fixture_id = sync._resolve_fixture(row)
                if fixture_id is None:
                    sync._store_observation(row, snapshot, None)
                elif fixture_id in unbound:
                    candidates[fixture_id].append(row)
            bound = _commit_listing_bindings(sync, snapshot, candidates)
            diagnostics = [
                _listing_diagnostic(
                    fixture,
                    fixtures[fixture],
                    near,
                    candidates.get(fixture, []),
                    sync.kickoff_tolerance,
                )
                for fixture in unbound
            ]
            record_discovery(sync.connection, now, diagnostics, snapshot, CHANGE_FEED_RETENTION)
        session.counts.newly_mapped += bound
    except (Error, ValueError) as failure:
        sync.connection.rollback()
        session.counts.errors["discovery"] = str(failure).splitlines()[0][:300]
        return False
    return True


def _listing_diagnostic(
    fixture: UUID,
    kickoff: datetime,
    rows: list[PitchApiFixture],
    verified: list[PitchApiFixture],
    tolerance: timedelta,
) -> tuple[UUID, datetime, str, list[str]]:
    if verified:
        reason = "MAPPED" if len(verified) == 1 else "AMBIGUOUS_NATIVE_IDS"
    elif any(abs(row.kickoff_at - kickoff) <= tolerance for row in rows):
        reason = "NO_VERIFIED_CANDIDATE"
    else:
        reason = "NO_CANDIDATE_IN_LISTING_WINDOW"
    return fixture, kickoff, reason, sorted({row.provider_match_id for row in verified})


def _still_unmapped(session: _Session, fixtures: dict[UUID, datetime]) -> set[UUID]:
    mapped = session.sync.connection.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.match_id=ANY(%s) AND m.valid_to IS NULL""",
        (list(fixtures),),
    ).fetchall()
    return fixtures.keys() - {row[0] for row in mapped}


def _commit_listing_bindings(
    sync: OperationalProviderSync,
    snapshot: UUID,
    candidates: dict[UUID, list[PitchApiFixture]],
) -> int:
    bound = 0
    for fixture_id, group in candidates.items():
        if len(group) == 1:
            row = group[0]
            resolved = sync._resolve_fixture(row, snapshot)
            if resolved != fixture_id:
                raise ValueError("verified live listing candidate changed during discovery")
            # The change feed supplies the first canonical state after merging
            # any updates newer than this cached listing.
            sync._store_observation(row, snapshot, resolved)
            bound += 1
            continue
        native_ids = sorted(row.provider_match_id for row in group)
        for row in group:
            sync._store_observation(row, snapshot, None)
            sync._record_mapping_decision(
                row,
                snapshot,
                fixture_id,
                "REVIEW_REQUIRED",
                "multiple Soccerway native IDs identify the same live fixture",
                {"competing_provider_match_ids": native_ids},
            )
    return bound


def _read_live_listing(session: _Session, day: date, now: datetime) -> SoccerwayResponse | None:
    session.listing_attempts[day] = now
    session.listing_coverage.pop(day, None)
    session.listed.pop(day, None)
    if not session.client.requestable(day):
        return None
    response = _request(session.counts, "listing", partial(session.client.matches_by_date, day))
    if response is None:
        return None
    try:
        listed = listing_matches(response, requested_day=day)
    except ValueError as failure:
        session.counts.failed_requests += 1
        session.counts.errors["listing"] = str(failure)[:300]
        return None
    session.counts.listing_requests += 1
    session.listed[day] = response
    session.listing_coverage[day] = _listing_coverage(listed, response.fetched_at)
    _merge_listed_matches(session, listed, session.listing_coverage[day], response.fetched_at)
    return response


def _listing_coverage(listed: dict[str, LiveMatch], fetched_at: datetime) -> set[str]:
    covered = set()
    for native_id, match in listed.items():
        try:
            row = live_observation(match, fetched_at, None)
        except ValueError:
            continue
        if row is not None and (
            row.status not in ("LIVE", "HALF_TIME") or row.home_score is not None
        ):
            covered.add(native_id)
    return covered


def _merge_listed_matches(
    session: _Session, listed: dict[str, LiveMatch], coverage: set[str], fetched_at: datetime
) -> None:
    for match, incoming in listed.items():
        since = session.unclocked_at.get(match)
        if match in coverage and since and fetched_at - since >= CHANGE_FEED_RETENTION:
            # The listing can rebuild this target after the feed's retention window.
            session.matches.pop(match, None)
        current = session.matches.get(match)
        # A periodic listing may predate a clocked change. Keep the merged
        # change state. Rebootstrap clears it when change continuity is lost.
        if current is not None and (current.updated_at is not None or current == incoming):
            continue
        session.matches[match] = incoming
        if match in session.polled:
            session.unobserved.add(match)


def _read_listings(session: _Session, now: datetime) -> bool:
    """Refresh due listings, recording coverage for each successfully read day."""
    failures = session.counts.failed_requests
    days = {t.kickoff_at.astimezone(UTC).date() for t in session.polled.values()}
    for day in sorted(days):
        attempted = session.listing_attempts.get(day)
        if attempted is None or now - attempted >= LISTING_REFRESH_EVERY:
            if day in session.listed:
                session.counts.listing_rereads += 1
            _read_live_listing(session, day, now)
    return session.counts.failed_requests > failures


def _poll_changes(session: _Session, now: datetime) -> None:
    counts = session.counts
    response = _request(counts, "changes", session.client.live_changes)
    if response is None:
        session.failures += 1
        return
    unclocked: set[str] = set()
    try:
        changed = apply_live_changes(session.matches, response, unclocked=unclocked)
    except (ValueError, OverflowError, OSError) as failure:
        session.failures += 1
        counts.failed_requests += 1
        counts.errors["changes"] = str(failure)[:300]
        _retain_held_live_response(session, response, parse_failed=True)
        return
    session.failures = 0
    counts.change_requests += 1
    counts.changes_seen += len(changed)
    offered = (set(changed) | session.unobserved) & set(session.polled)
    session.unobserved.clear()
    uncertain = unclocked & session.polled.keys()
    for match in uncertain:
        session.unclocked_at.setdefault(match, response.fetched_at)
    _observe(session, response, changed, offered, retain_evidence=bool(uncertain))
    # A bare empty body is a valid poll response. It supplies no fixture
    # evidence and cannot bridge a gap in the change feed.
    if response.raw:
        session.last_change_at = now
        _confirm(session, response.fetched_at, offered)


def _interval(session: _Session, now: datetime, poll: float, idle: float) -> float:
    if session.failures:
        return min(MAX_FAILURE_INTERVAL, poll * float(2 ** min(session.failures, 4)))
    started = any(t.kickoff_at <= now for t in session.polled.values())
    return poll if started else idle


def _select(counts: LiveCounts, targets: list[LiveTarget], mode: str) -> dict[str, LiveTarget]:
    """Count why each target needs Soccerway; keep those it should poll."""
    counts.targets = max(counts.targets, len(targets))
    counts.fallback_reasons.clear()
    skipped = 0
    for target in targets:
        if target.fallback_reason is None:
            skipped += 1
        else:
            reason = target.fallback_reason
            counts.fallback_reasons[reason] = counts.fallback_reasons.get(reason, 0) + 1
    polled = {
        t.provider_match_id: t
        for t in targets
        if mode == "primary" or t.fallback_reason is not None
    }
    counts.skipped_preferred_fresh = 0 if mode == "primary" else skipped
    counts.polled_targets = max(counts.polled_targets, len(polled))
    return polled


def _request(
    counts: LiveCounts, name: str, fetch: Callable[[], SoccerwayResponse]
) -> SoccerwayResponse | None:
    try:
        return fetch()
    except HistoryDeferred as deferral:
        counts.ended = str(deferral)
        counts.errors[name] = f"{deferral} until {deferral.until.isoformat()}"
        raise
    except (ProviderFetchError, OSError, ValueError) as failure:
        counts.failed_requests += 1
        counts.errors[name] = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
        return None


def _observe(
    session: _Session,
    response: SoccerwayResponse,
    changed: dict[str, dict[str, str]],
    offered: set[str],
    *,
    retain_evidence: bool,
) -> None:
    """Prepare newly offered observations and retry uncommitted rows from their source."""
    counts = session.counts
    for match_id in sorted(offered):
        session.unretained.add(match_id)
        change = changed.get(match_id)
        day = session.polled[match_id].kickoff_at.astimezone(UTC).date()
        evidence = response if change is not None else session.listed.get(day)
        if evidence is None:
            continue
        # A newer held or rejected state must still block freshness confirmation.
        session.pending.pop(match_id, None)
        try:
            row = live_observation(session.matches[match_id], evidence.fetched_at, change)
        except ValueError as failure:
            counts.errors[f"match:{match_id}"] = str(failure)[:300]
            continue
        if row is None:
            counts.held_finals += 1
            retain_evidence |= change is not None
            continue
        since = session.unclocked_at.get(match_id)
        if since is not None and not _can_recheck_unclocked(row, change, since):
            continue
        if row.source_updated_at is not None and change is not None:
            counts.change_lags.append(
                int((evidence.fetched_at - row.source_updated_at).total_seconds())
            )
        resource = "live-changes" if change is not None else f"live-listing-{day}"
        session.pending[match_id] = _LiveOffer(row, evidence, resource)
    if retain_evidence:
        _retain_held_live_response(session, response)
    _retain_live_offers(session)


def _can_recheck_unclocked(
    row: PitchApiFixture, change: dict[str, str] | None, since: datetime
) -> bool:
    return (
        row.live_score_pairs_agree
        or row.status == "FINISHED"
        or (change is None and row.observed_at - since >= CHANGE_FEED_RETENTION)
    )


def _retain_held_live_response(
    session: _Session, response: SoccerwayResponse, *, parse_failed: bool = False
) -> None:
    try:
        resource = "live-changes-invalid" if parse_failed else "live-changes"
        session.sync._record_response(resource, response, parse_failed=parse_failed)
        session.sync.connection.commit()
    except (Error, ValueError) as failure:
        session.sync.connection.rollback()
        session.counts.errors["held_evidence"] = (str(failure).splitlines() or [""])[0][:300]


def _retain_live_offers(session: _Session) -> None:
    by_evidence: dict[tuple[str, str], list[_LiveOffer]] = defaultdict(list)
    for offer in session.pending.values():
        if offer.attempts < MAX_OBSERVATION_ATTEMPTS:
            by_evidence[offer.resource, offer.response.sha256].append(offer)
    for offers in by_evidence.values():
        _retain_live_batch(session, offers)


def _retain_live_batch(session: _Session, offers: list[_LiveOffer]) -> None:
    for offer in offers:
        offer.attempts += 1
    sync, counts = session.sync, session.counts
    first = offers[0]
    try:
        snapshot = sync._record_response(first.resource, first.response)
        sync.connection.commit()
        ingested = SyncCounts()
        rows = [offer.row for offer in offers]
        retained = sync._ingest_observations(rows, snapshot, ingested, create_missing=False)
        held = [
            fixture_id
            for row, fixture_id in retained
            if row.provider_match_id in session.unclocked_at and fixture_id is not None
        ]
        current = _canonical_scores(session, held) if held else {}
        sync.connection.commit()
    except (Error, ValueError) as failure:
        sync.connection.rollback()
        counts.errors["ingest"] = (str(failure).splitlines() or [""])[0][:300]
        return
    for row, fixture_id in retained:
        match_id = row.provider_match_id
        session.pending.pop(match_id, None)
        if fixture_id == session.polled[match_id].fixture_id:
            session.unretained.discard(match_id)
            if current.get(fixture_id) == (row.status, row.home_score, row.away_score):
                session.unclocked_at.pop(match_id, None)
    if ingested.failed:
        counts.errors["ingest"] = f"{ingested.failed} Soccerway observations failed to commit"
    counts.observations += ingested.inserted
    counts.canonical_updates += ingested.updated


def _canonical_scores(
    session: _Session, fixtures: list[UUID]
) -> dict[UUID, tuple[str, int | None, int | None]]:
    """Check which held scores the existing canonical rules actually accepted."""
    rows = session.sync.connection.execute(
        """SELECT fixture_id,status,home_score,away_score FROM football.product_fixtures
           WHERE fixture_id=ANY(%s)""",
        (fixtures,),
    )
    return {fixture: (status, home, away) for fixture, status, home, away in rows}


def _confirm(session: _Session, fetched_at: datetime, offered: set[str]) -> None:
    """Record that each polled match's retained state is still current.

    A successful change poll that names no change for a merged match confirms its
    latest retained observation as of the poll, so freshness and failover see
    Soccerway as current without storing an unchanged row again. A match whose
    newest state was not retained is never confirmed.
    """
    sync = session.sync
    covered = set().union(*session.listing_coverage.values())
    current = sorted(
        (session.polled.keys() & covered)
        - offered
        - session.unretained
        - session.unclocked_at.keys()
    )
    if not current:
        return
    try:
        cursor = sync.connection.execute(
            """UPDATE football.product_provider_fixture_observations o
               SET last_fetched_at=%s
               FROM (SELECT DISTINCT ON (provider_match_id) observation_id
                     FROM football.product_provider_fixture_observations
                     WHERE provider_code=%s AND provider_match_id=ANY(%s)
                     ORDER BY provider_match_id,observed_at DESC,observation_id DESC) latest
               WHERE o.observation_id=latest.observation_id AND o.last_fetched_at<%s
               RETURNING o.canonical_fixture_id""",
            (fetched_at, PROVIDER, current, fetched_at),
        )
        fixtures = {str(row[0]) for row in cursor.fetchall() if row[0] is not None}
        sync.connection.commit()
    except Error as failure:
        sync.connection.rollback()
        session.counts.errors["confirm"] = (str(failure).splitlines() or [""])[0][:300]
        return
    session.counts.confirmed += len(fixtures)
    session.counts.covered_fixtures |= fixtures
