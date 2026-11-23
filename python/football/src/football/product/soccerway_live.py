"""Soccerway as MatchForge's tertiary live-score source (``SOCCERWAY_LIVE``).

Live priority is FotMob, then PitchAPI, then Soccerway. In ``fallback`` mode a
Soccerway match is polled only while neither preferred provider covers its
fixture: neither is bound to it, both last fetched it longer ago than
``fallback_after``, or neither reports play some minutes after kickoff. Being
slower never disqualifies Soccerway; it only decides when it is asked.

Each run reads the daily listing once (a complete row per match, served from a
CDN cache up to about 150 seconds old) and then polls the change feed
(``r_1_1``, uncached, about 280 seconds of changes) every ``poll_interval`` for
up to ``seconds``. Because the change window is longer than the listing's cache
age, the listing plus every later change is the match's current state.

Observations go through the shared owner (``OperationalProviderSync``): identity
resolution, ``live_update_order`` against FotMob's and PitchAPI's evidence, and
the canonical lifecycle rules. A stale or unordered Soccerway row never overwrites
newer evidence, and a final is observed only with its stated final score.

This lane is independent of result recovery and historical backfill: a live
failure stops neither, and neither waits for it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from psycopg import Error

from football.product.operational_support import SyncCounts
from football.providers.base import ProviderFetchError
from football.providers.soccerway import (
    LiveMatch,
    SoccerwayClient,
    SoccerwayResponse,
    apply_live_changes,
    listing_matches,
    live_observation,
)

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync

PROVIDER = "soccerway"
LIVE_MODES = ("fallback", "all")
LIVE_WINDOW_BEFORE_KICKOFF = timedelta(minutes=5)
LIVE_WINDOW_AFTER_KICKOFF = timedelta(minutes=150)
DEFAULT_FALLBACK_AFTER = timedelta(seconds=240)
PREFERRED_START_GRACE = timedelta(minutes=3)
DEFAULT_RUN_SECONDS = 90
DEFAULT_POLL_INTERVAL = 15.0
_OPEN = ("SCHEDULED", "LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED")
_PLAYING = ("LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED", "FINISHED")


@dataclass(frozen=True, slots=True)
class LiveTarget:
    provider_match_id: str
    fixture_id: Any
    kickoff_at: datetime
    # Why FotMob and PitchAPI do not cover this match now; None when one does.
    fallback_reason: str | None


@dataclass(slots=True)
class LiveCounts:
    mode: str = "fallback"
    targets: int = 0
    polled_targets: int = 0
    skipped_preferred_fresh: int = 0
    fallback_reasons: dict[str, int] = field(default_factory=dict)
    listing_requests: int = 0
    change_requests: int = 0
    failed_requests: int = 0
    changes_seen: int = 0
    observations: int = 0
    canonical_updates: int = 0
    held_finals: int = 0
    max_change_lag_seconds: int | None = None
    errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "targets": self.targets,
            "polled_targets": self.polled_targets,
            "skipped_preferred_fresh": self.skipped_preferred_fresh,
            "fallback_reasons": dict(sorted(self.fallback_reasons.items())),
            "listing_requests": self.listing_requests,
            "change_requests": self.change_requests,
            "failed_requests": self.failed_requests,
            "changes_seen": self.changes_seen,
            "observations": self.observations,
            "canonical_updates": self.canonical_updates,
            "held_finals": self.held_finals,
            "max_change_lag_seconds": self.max_change_lag_seconds,
            "errors": dict(sorted(self.errors.items())),
        }


def live_targets(
    connection: Any, now: datetime, *, fallback_after: timedelta = DEFAULT_FALLBACK_AFTER
) -> list[LiveTarget]:
    """Verified open fixtures in the live window with one exact Soccerway match.

    Each carries why the preferred providers do not cover it, or None.
    """
    rows = connection.execute(
        """WITH mapped AS (
               SELECT m.provider_match_id,f.fixture_id,f.kickoff_at,
                      count(*) OVER (PARTITION BY f.fixture_id) AS bindings
               FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
               JOIN football.product_effective_fixtures f ON f.fixture_id=m.match_id
               WHERE m.valid_to IS NULL AND m.mapping_confidence=1
                 AND f.identity_status='VERIFIED' AND f.status=ANY(%(open)s)
                 AND f.kickoff_at BETWEEN %(earliest)s AND %(latest)s
                 AND NOT EXISTS (
                     SELECT 1 FROM football.fixture_identity_resolutions r
                     WHERE r.member_fixture_id=f.fixture_id AND r.active
                       AND r.representative_fixture_id<>r.member_fixture_id))
           SELECT x.provider_match_id,x.fixture_id,x.kickoff_at,
                  CASE WHEN preferred.last_fetched_at IS NULL THEN 'PREFERRED_UNBOUND'
                       WHEN preferred.last_fetched_at<%(stale_before)s THEN 'PREFERRED_STALE'
                       WHEN x.kickoff_at<=%(started_before)s
                        AND NOT preferred.playing THEN 'PREFERRED_NOT_PLAYING_AFTER_KICKOFF'
                  END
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
            "playing": list(_PLAYING),
            "earliest": now - LIVE_WINDOW_AFTER_KICKOFF,
            "latest": now + LIVE_WINDOW_BEFORE_KICKOFF,
            "stale_before": now - fallback_after,
            "started_before": now - PREFERRED_START_GRACE,
        },
    ).fetchall()
    connection.commit()
    return [LiveTarget(*row) for row in rows]


def run_soccerway_live(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    mode: str = "fallback",
    fallback_after: timedelta = DEFAULT_FALLBACK_AFTER,
    seconds: float = DEFAULT_RUN_SECONDS,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """One bounded live pass. Requests nothing when no fixture needs Soccerway."""
    if mode not in LIVE_MODES:
        raise ValueError("Soccerway live mode must be fallback or all")
    counts = LiveCounts(mode=mode)
    start = clock()
    polled = _select(
        counts, live_targets(sync.connection, start, fallback_after=fallback_after), mode
    )
    if not polled:
        return counts.to_dict()
    matches: dict[str, LiveMatch] = {}
    for day in sorted({t.kickoff_at.astimezone(UTC).date() for t in polled.values()}):
        response = _request(counts, "listing", lambda d=day: client.matches_by_date(d))
        if response is not None:
            counts.listing_requests += 1
            matches.update(listing_matches(response))
    if not any(match in matches for match in polled):
        counts.errors["listing"] = "SOCCERWAY_LIVE_TARGETS_NOT_LISTED"
        return counts.to_dict()
    # The listing is observed only after the first change poll: a match the
    # change feed touched carries the source's clock, and a cached listing row
    # observed first would otherwise stand as newer evidence than that change.
    first = True
    while True:
        response = _request(counts, "changes", client.live_changes)
        if response is not None:
            counts.change_requests += 1
            changed = apply_live_changes(matches, response)
            counts.changes_seen += len(changed)
            _observe(sync, counts, response, matches, polled, changed, include_unchanged=first)
            first = False
        if (clock() - start).total_seconds() + poll_interval > seconds:
            break
        sleep(poll_interval)
    return counts.to_dict()


def _select(counts: LiveCounts, targets: list[LiveTarget], mode: str) -> dict[str, LiveTarget]:
    """Count why each target needs Soccerway; keep those it should poll."""
    counts.targets = len(targets)
    for target in targets:
        if target.fallback_reason is None:
            counts.skipped_preferred_fresh += 1
        else:
            reason = target.fallback_reason
            counts.fallback_reasons[reason] = counts.fallback_reasons.get(reason, 0) + 1
    polled = {
        t.provider_match_id: t for t in targets if mode == "all" or t.fallback_reason is not None
    }
    counts.polled_targets = len(polled)
    return polled


def _request(
    counts: LiveCounts, name: str, fetch: Callable[[], SoccerwayResponse]
) -> SoccerwayResponse | None:
    try:
        return fetch()
    except (ProviderFetchError, OSError, ValueError) as failure:
        counts.failed_requests += 1
        counts.errors[name] = (str(failure).splitlines() or [type(failure).__name__])[0][:300]
        return None


def _observe(
    sync: OperationalProviderSync,
    counts: LiveCounts,
    response: SoccerwayResponse,
    matches: dict[str, LiveMatch],
    polled: dict[str, LiveTarget],
    changed: dict[str, dict[str, str]],
    *,
    include_unchanged: bool,
) -> None:
    """Retain the response, then offer each polled match's current state.

    A match the change feed did not touch is offered once a run, from its listing
    row, without a source clock.
    """
    rows = []
    for match_id in polled:
        match = matches.get(match_id)
        if match is None or (match_id not in changed and not include_unchanged):
            continue
        change = changed.get(match_id)
        try:
            row = live_observation(match, response.fetched_at, change)
        except ValueError as failure:
            counts.errors[f"match:{match_id}"] = str(failure)[:300]
            continue
        if row is None:
            counts.held_finals += 1
            continue
        if row.source_updated_at is not None:
            lag = int((response.fetched_at - row.source_updated_at).total_seconds())
            counts.max_change_lag_seconds = max(counts.max_change_lag_seconds or 0, lag)
        rows.append(row)
    if not rows:
        return
    try:
        resource = "live-changes"
        snapshot = sync._record_response(resource, response)
        sync.connection.commit()
        offered = SyncCounts()
        sync._ingest_observations(rows, snapshot, offered, create_missing=False)
        sync.connection.commit()
    except (Error, ValueError) as failure:
        sync.connection.rollback()
        counts.errors["ingest"] = (str(failure).splitlines() or [""])[0][:300]
        return
    counts.observations += offered.inserted
    counts.canonical_updates += offered.updated
