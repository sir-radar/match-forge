"""Scheduled PitchAPI live snapshots for qualified in-play bindings (gate 4).

Owner decision ``AUTHORIZE_UNIFIED_P05_RELEASE_AND_FOLLOW_UP_GATES_V1`` approves
PitchAPI live scheduling under the conditions of
``docs/architecture/unified-redesign-2026-11-10/p03-follow-up.md`` section 3:

- poll only PitchAPI matches whose latest observation is bound to a verified,
  non-duplicate canonical fixture that is in play;
- convert each snapshot into the existing observation and canonical-publication
  path, with PitchAPI's own ``fetched_at`` as the observation time;
- stay inside the ``PITCHAPI_SYNC`` lane (this runs in that sync run), within
  60 live requests a minute per key and 10 seconds per match, and stop the run
  on a 429 so ``Retry-After`` applies to the whole key;
- report monitoring counts on every run, and stop polling entirely when
  ``MATCHFORGE_PITCHAPI_LIVE_ENABLED`` is not ``true`` (the rollback switch).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Error

from football.product.history_requests import HistoryDeferred
from football.product.operational_support import SyncCounts
from football.providers.pitchapi import (
    LIVE_MATCH_MIN_INTERVAL,
    LIVE_REQUESTS_PER_MINUTE,
    PitchApiClient,
    PitchApiFixture,
    PitchApiLiveBudget,
    PitchApiLiveSnapshot,
    parse_pitchapi_live_snapshot,
)

# A match is polled from shortly before kickoff until this long after it; a
# fixture still open later belongs to result recovery, not live polling.
LIVE_WINDOW_BEFORE_KICKOFF = timedelta(minutes=5)
LIVE_WINDOW_AFTER_KICKOFF = timedelta(minutes=150)
DEFAULT_LIVE_MAX_MATCHES = 20
_OPEN_STATUSES = ("SCHEDULED", "LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED")
# FotMob and Soccerway are primary (#505). In fallback mode PitchAPI polls a match
# only when neither is bound to it, the freshest one's last fetch is older than
# this, or it has not reported play some minutes after kickoff. Measured on 16
# November, FotMob's median gap between runs was 111 s (p95 493 s); a Soccerway
# session confirms each match every 15 s. 150 s is more than one 2-minute FotMob
# cycle and ten missed Soccerway polls (240 s before Soccerway was primary).
LIVE_MODES = ("fallback", "all")
DEFAULT_FALLBACK_AFTER = timedelta(seconds=150)
FOTMOB_START_GRACE = timedelta(minutes=3)
_PLAYING = ("LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED", "FINISHED")


@dataclass(frozen=True, slots=True)
class LiveTarget:
    provider_match_id: str
    fixture_id: UUID
    provider_competition_id: str
    provider_competition_name: str | None
    provider_home_team_id: str
    home_team_name: str
    provider_away_team_id: str
    away_team_name: str
    kickoff_at: datetime
    # Why FotMob does not suffice for this match now; None when FotMob is fresh.
    fallback_reason: str | None = None


@dataclass(slots=True)
class LivePollCounts:
    enabled: bool = False
    mode: str = "fallback"
    qualified_targets: int = 0
    skipped_fotmob_fresh: int = 0
    fallback_reasons: dict[str, int] = field(default_factory=dict)
    allowance: int = 0
    requests: int = 0
    successful: int = 0
    rate_limited: int = 0
    deferred: int = 0
    failed: int = 0
    stale_snapshots: int = 0
    max_snapshot_age_seconds: int | None = None
    observations_inserted: int = 0
    accepted: int = 0
    canonical_updates: int = 0
    refused: int = 0
    refusal_reasons: dict[str, int] = field(default_factory=dict)

    def refuse(self, reason: str) -> None:
        self.refused += 1
        self.refusal_reasons[reason] = self.refusal_reasons.get(reason, 0) + 1

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "qualified_targets": self.qualified_targets,
            "skipped_fotmob_fresh": self.skipped_fotmob_fresh,
            "fallback_reasons": dict(sorted(self.fallback_reasons.items())),
            "allowance": self.allowance,
            "requests": self.requests,
            "successful": self.successful,
            "rate_limited": self.rate_limited,
            "deferred": self.deferred,
            "failed": self.failed,
            "stale_snapshots": self.stale_snapshots,
            "max_snapshot_age_seconds": self.max_snapshot_age_seconds,
            "observations_inserted": self.observations_inserted,
            "accepted": self.accepted,
            "canonical_updates": self.canonical_updates,
            "refused": self.refused,
            "refusal_reasons": dict(sorted(self.refusal_reasons.items())),
        }


def _validate_live_settings(max_matches: int, mode: str) -> None:
    if not 1 <= max_matches <= LIVE_REQUESTS_PER_MINUTE:
        raise ValueError("PitchAPI live max matches must be between 1 and 60")
    if mode not in LIVE_MODES:
        raise ValueError("PitchAPI live mode must be fallback or all")


def live_resource_name(match_id: str) -> str:
    return f"live-{match_id}"


class PitchApiLivePollMixin:
    """Poll ``/v1/matches/{id}/live`` for qualified in-play PitchAPI bindings."""

    connection: Any
    provider_code: str

    def qualified_live_targets(
        self,
        now: datetime,
        limit: int,
        *,
        fallback_after: timedelta = DEFAULT_FALLBACK_AFTER,
    ) -> list[LiveTarget]:
        """PitchAPI matches bound to a verified in-play canonical fixture.

        The latest observation of each PitchAPI match must carry the binding, the
        fixture must be verified and not a resolved duplicate member, and no other
        PitchAPI match may be bound to the same fixture. Each target carries the
        reason neither FotMob nor Soccerway covers it now (unbound, stale, or not yet
        reporting play after kickoff), or None. Uncovered matches come first, then least
        recently polled.
        """
        rows = self.connection.execute(
            """WITH latest AS (
                   SELECT DISTINCT ON (o.provider_match_id) o.*
                   FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code = 'pitchapi'
                     AND o.kickoff_at BETWEEN %(earliest)s AND %(latest)s
                   ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC
               ), bound AS (
                   SELECT l.*, count(*) OVER (PARTITION BY l.canonical_fixture_id) AS bindings
                   FROM latest l WHERE l.canonical_fixture_id IS NOT NULL
               )
               SELECT b.provider_match_id, f.fixture_id, b.provider_competition_id,
                      b.provider_competition_name, b.provider_home_team_id,
                      b.provider_home_team_name, b.provider_away_team_id,
                      b.provider_away_team_name, b.kickoff_at,
                      CASE WHEN primary_live.last_fetched_at IS NULL THEN 'PRIMARY_UNBOUND'
                           WHEN primary_live.last_fetched_at < %(stale_before)s
                           THEN 'PRIMARY_STALE'
                           WHEN f.kickoff_at <= %(started_before)s
                            AND NOT primary_live.status = ANY(%(playing)s)
                           THEN 'PRIMARY_NOT_PLAYING_AFTER_KICKOFF'
                      END AS fallback_reason
               FROM bound b
               JOIN football.product_effective_fixtures f ON f.fixture_id = b.canonical_fixture_id
               LEFT JOIN LATERAL (
                   -- The freshest primary provider (FotMob or Soccerway) covers it.
                   SELECT o.last_fetched_at, o.canonical_status AS status
                   FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code IN ('fotmob', 'soccerway')
                     AND o.canonical_fixture_id = f.fixture_id
                   ORDER BY o.last_fetched_at DESC, o.observed_at DESC LIMIT 1
               ) primary_live ON true
               LEFT JOIN football.product_provider_refresh_state r
                 ON r.provider_code = 'pitchapi'
                AND r.resource_name = 'live-' || b.provider_match_id
               WHERE b.bindings = 1
                 AND f.identity_status = 'VERIFIED'
                 AND f.status = ANY(%(open)s)
                 AND f.kickoff_at BETWEEN %(earliest)s AND %(latest)s
                 AND b.provider_home_team_id IS NOT NULL AND b.provider_away_team_id IS NOT NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM football.fixture_identity_resolutions res
                     WHERE res.member_fixture_id = f.fixture_id AND res.active
                       AND res.representative_fixture_id <> res.member_fixture_id)
                 -- Refresh state is written on the database clock; compare on it too.
                 AND (r.next_attempt_at IS NULL OR r.next_attempt_at <= clock_timestamp())
               ORDER BY 10 NULLS LAST, r.last_attempt_at NULLS FIRST, f.kickoff_at,
                        b.provider_match_id
               LIMIT %(limit)s""",
            {
                "earliest": now - LIVE_WINDOW_AFTER_KICKOFF,
                "latest": now + LIVE_WINDOW_BEFORE_KICKOFF,
                "open": list(_OPEN_STATUSES),
                "limit": limit,
                "stale_before": now - fallback_after,
                "started_before": now - FOTMOB_START_GRACE,
                "playing": list(_PLAYING),
            },
        ).fetchall()
        return [
            LiveTarget(
                provider_match_id=row[0],
                fixture_id=row[1],
                provider_competition_id=row[2],
                provider_competition_name=row[3],
                provider_home_team_id=row[4],
                home_team_name=row[5] or row[4],
                provider_away_team_id=row[6],
                away_team_name=row[7] or row[6],
                kickoff_at=row[8],
                fallback_reason=row[9],
            )
            for row in rows
        ]

    def _live_requests_last_minute(self) -> int:
        row = self.connection.execute(
            """SELECT count(*) FROM football.product_provider_refresh_state
               WHERE provider_code = 'pitchapi' AND resource_name LIKE 'live-%%'
                 AND last_attempt_at > clock_timestamp() - interval '1 minute'"""
        ).fetchone()
        return int(row[0]) if row else 0

    def _claim_live(self, match_id: str) -> datetime | None:
        row = self.connection.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code, resource_name, last_attempt_at, next_attempt_at)
               VALUES ('pitchapi', %s, clock_timestamp(), clock_timestamp() + %s)
               ON CONFLICT (provider_code, resource_name) DO UPDATE
               SET last_attempt_at = EXCLUDED.last_attempt_at,
                   next_attempt_at = EXCLUDED.next_attempt_at
               WHERE football.product_provider_refresh_state.next_attempt_at
                     <= clock_timestamp()
               RETURNING last_attempt_at""",
            (live_resource_name(match_id), LIVE_MATCH_MIN_INTERVAL),
        ).fetchone()
        self._release_row_transaction()  # type: ignore[attr-defined]
        return row[0] if row else None

    def _finish_live(self, match_id: str, error: str | None) -> None:
        self.connection.execute(
            """UPDATE football.product_provider_refresh_state
               SET last_success_at = CASE WHEN %s::text IS NULL
                                          THEN clock_timestamp() ELSE last_success_at END,
                   failed_requests = CASE WHEN %s::text IS NULL THEN 0
                                          ELSE failed_requests + 1 END,
                   last_error = %s
               WHERE provider_code = 'pitchapi' AND resource_name = %s""",
            (error, error, error, live_resource_name(match_id)),
        )
        self._release_row_transaction()  # type: ignore[attr-defined]

    def _select_live_targets(
        self,
        now: datetime,
        allowance: int,
        mode: str,
        fallback_after: timedelta,
        counts: LivePollCounts,
    ) -> list[LiveTarget]:
        """Fallback targets sort first, so the allowance goes to them before any match
        FotMob already covers; in fallback mode covered matches are skipped."""
        candidates = self.qualified_live_targets(
            now, LIVE_REQUESTS_PER_MINUTE, fallback_after=fallback_after
        )
        counts.qualified_targets = len(candidates)
        for item in candidates:
            if item.fallback_reason is None:
                counts.skipped_fotmob_fresh += int(mode == "fallback")
            else:
                reasons = counts.fallback_reasons
                reasons[item.fallback_reason] = reasons.get(item.fallback_reason, 0) + 1
        eligible = [c for c in candidates if mode == "all" or c.fallback_reason is not None]
        return eligible[:allowance]

    def poll_pitchapi_live(
        self,
        client: PitchApiClient,
        now: datetime,
        *,
        enabled: bool,
        max_matches: int = DEFAULT_LIVE_MAX_MATCHES,
        mode: str = "fallback",
        fallback_after: timedelta = DEFAULT_FALLBACK_AFTER,
    ) -> dict[str, object]:
        _validate_live_settings(max_matches, mode)
        counts = LivePollCounts(enabled=enabled, mode=mode)
        if not enabled or self.provider_code != "pitchapi":
            return counts.to_dict()
        allowance = min(max_matches, LIVE_REQUESTS_PER_MINUTE - self._live_requests_last_minute())
        counts.allowance = max(allowance, 0)
        if allowance <= 0:
            return counts.to_dict()
        targets = self._select_live_targets(now, allowance, mode, fallback_after, counts)
        budget = PitchApiLiveBudget(per_minute=allowance)
        for target in targets:
            moment = datetime.now(now.tzinfo)
            if budget.wait_seconds(target.provider_match_id, moment) > 0:
                break
            if self._claim_live(target.provider_match_id) is None:
                continue
            budget.record(target.provider_match_id, moment)
            counts.requests += 1
            try:
                response = client.live_match(target.provider_match_id)
            except HistoryDeferred as deferral:
                # A 429 or an active Retry-After defers the whole key; stop the run.
                if deferral.args and deferral.args[0] == "PROVIDER_RETRY_AFTER":
                    counts.rate_limited += 1
                else:
                    counts.deferred += 1
                self._finish_live(target.provider_match_id, str(deferral))
                break
            except (OSError, RuntimeError, ValueError) as error:
                counts.failed += 1
                self._finish_live(target.provider_match_id, str(error).splitlines()[0][:200])
                continue
            counts.successful += 1
            refusal = self._publish_live_snapshot(target, response, counts)
            self._finish_live(target.provider_match_id, refusal)
        return counts.to_dict()

    def _publish_live_snapshot(
        self, target: LiveTarget, response: Any, counts: LivePollCounts
    ) -> str | None:
        snapshot_id = self._record_response(  # type: ignore[attr-defined]
            live_resource_name(target.provider_match_id), response
        )
        self._release_row_transaction()  # type: ignore[attr-defined]
        try:
            live = parse_pitchapi_live_snapshot(response)
        except ValueError as error:
            counts.refuse("INVALID_SNAPSHOT")
            return f"INVALID_SNAPSHOT: {str(error).splitlines()[0][:160]}"
        if live.stale:
            counts.stale_snapshots += 1
        if live.age_seconds is not None:
            counts.max_snapshot_age_seconds = max(
                counts.max_snapshot_age_seconds or 0, live.age_seconds
            )
        if (live.provider_home_team_id, live.provider_away_team_id) != (
            target.provider_home_team_id,
            target.provider_away_team_id,
        ):
            counts.refuse("TEAM_MISMATCH")
            return "TEAM_MISMATCH"
        row = live_snapshot_observation(target, live)
        ingest = SyncCounts()
        try:
            resolved = self._ingest_observations(  # type: ignore[attr-defined]
                [row], snapshot_id, ingest, create_missing=False
            )
        except Error as error:
            counts.refuse("INGEST_FAILED")
            return f"INGEST_FAILED: {str(error).splitlines()[0][:160]}"
        counts.observations_inserted += ingest.inserted
        fixture = resolved[0][1] if resolved else None
        if ingest.failed or fixture != target.fixture_id:
            counts.refuse("BINDING_NOT_REQUALIFIED")
            return "BINDING_NOT_REQUALIFIED"
        counts.accepted += 1
        counts.canonical_updates += ingest.updated
        return None


def live_snapshot_observation(target: LiveTarget, live: PitchApiLiveSnapshot) -> PitchApiFixture:
    """The observation a live snapshot stands for, timed by PitchAPI's own fetch.

    A stale snapshot keeps its original ``fetched_at`` so it is never presented as
    fresher than it is; ordering against FotMob uses the football clock first.
    """
    return PitchApiFixture(
        provider_match_id=target.provider_match_id,
        provider_competition_id=target.provider_competition_id,
        provider_home_team_id=target.provider_home_team_id,
        provider_away_team_id=target.provider_away_team_id,
        home_team_name=target.home_team_name,
        away_team_name=target.away_team_name,
        kickoff_at=target.kickoff_at,
        status=live.status,
        provider_status=live.provider_status,
        home_score=live.home_score,
        away_score=live.away_score,
        minute=live.minute,
        added_time=live.added_time,
        period=live.period,
        source_updated_at=None,
        observed_at=min(live.snapshot_at, live.observed_at),
        provider_competition_name=target.provider_competition_name,
    )
