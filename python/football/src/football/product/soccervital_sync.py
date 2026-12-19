"""SoccerVital operational synchronization, live polling, timed events, and result recovery."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import Any, cast
from uuid import UUID

from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.provider_admission import require_provider_permission
from football.product.result_recovery import recover_provider_results
from football.product.shared_feed_identity import FEED_ORIGIN, known_kickoffs
from football.providers.base import ProviderFetchError
from football.providers.normalization.soccervital import (
    map_status,
    normalize_events,
    normalize_events_payload,
    normalize_schedule,
    rows_to_fixtures,
)
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccervital import (
    SoccervitalClient,
    SoccervitalFetchError,
    SoccervitalLivescoreRow,
    SoccervitalRefusedError,
    SoccervitalResponse,
    parse_livescores_html,
    parse_match_page_params,
    parse_match_result_html,
    parse_schedule_html,
)

PROVIDER = "soccervital"
VALID_SYNC_MODES = ("all", "fixtures", "results", "events", "post_match")
_PAST_DAYS = -30
_FUTURE_DAYS = 2
TERMINAL = frozenset({"FINISHED", "AWARDED", "CANCELLED", "ABANDONED", "POSTPONED"})
UNUSABLE_ROW = "listing row without a known kickoff or status"
# Matches that left the live page are read once each, a bounded number per poll.
LIVE_LOOKBACK = timedelta(hours=6)
MAX_LIVE_FINALS = 20
# An unfinished match is looked for on each daily run until this age, then reported expired.
CARRY_FORWARD = timedelta(days=7)
# A final is read once more on a later run, so a correction published after it is kept.
RECHECK_WINDOW = timedelta(hours=48)
# Short enough that the nightly run rereads a final live polling stored that evening: the
# site can show a wrong score for minutes after full time.
RECHECK_AFTER = timedelta(hours=3)
# No regulation match ends sooner after kickoff than this.
SHORTEST_MATCH = timedelta(minutes=105)
# This many failures in a row mean the site is down, not that a match page is bad.
MAX_CONSECUTIVE_FAILURES = 8


_STOPPED = {
    "TIME_BUDGET": "The run reached its time limit",
    "SOURCE_UNAVAILABLE": "SoccerVital stopped answering",
    # The wording the access cooldown recognises.
    "ACCESS_REFUSED": "SoccerVital refused access",
}


def _ingest(
    sync: OperationalProviderSync,
    rows: Sequence[PitchApiFixture],
    snapshot_id: UUID,
    counts: SyncCounts,
) -> list[tuple[PitchApiFixture, UUID | None]]:
    """Store observations and update the fixtures they bind to; never creates a fixture."""
    resolved = sync._ingest_observations(
        rows, snapshot_id, counts, create_missing=False, defer_identity_conflicts=True
    )
    return cast(list[tuple[PitchApiFixture, UUID | None]], resolved)


def _in_window(day: date, today: date) -> bool:
    offset = (day - today).days
    return _PAST_DAYS <= offset <= _FUTURE_DAYS


def _fetch_day_listing(
    sync: OperationalProviderSync, client: SoccervitalClient, day: date, today: date
) -> tuple[SoccervitalResponse, Sequence[PitchApiFixture], dict[str, SoccervitalLivescoreRow]]:
    if day == today:
        response = client.fetch_livescores(live_only=False)
        html = response.raw.decode("utf-8", errors="replace")
        raw_rows = parse_livescores_html(html, base_url=response.resource_url)
        known = known_kickoffs(sync.connection, PROVIDER, [r.provider_match_id for r in raw_rows])
        rows = rows_to_fixtures(raw_rows, response, match_date=day, known_kickoffs=known)
        return response, rows, {row.provider_match_id: row for row in raw_rows}
    response = client.fetch_schedule_by_date(day, today=today)
    rows = normalize_schedule(response, match_date=day)
    return response, rows, {}


def _sync_fixtures_window(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    from_date: date,
    through_date: date,
    *,
    today: date,
    counts: SyncCounts,
) -> tuple[dict[str, tuple[PitchApiFixture, UUID | None]], dict[str, SoccervitalLivescoreRow], int]:
    resolved_batch: dict[str, tuple[PitchApiFixture, UUID | None]] = {}
    raw_by_id: dict[str, SoccervitalLivescoreRow] = {}
    skipped_out_of_window = 0
    day = through_date
    while day >= from_date:
        require_provider_permission(sync.connection, PROVIDER)
        sync.connection.commit()
        if not _in_window(day, today):
            skipped_out_of_window += 1
            day -= timedelta(days=1)
            continue
        sync.pacer.wait()
        counts.attempted_requests += 1
        try:
            response, rows, raw_map = _fetch_day_listing(sync, client, day, today)
        except ProviderFetchError:
            counts.failed += 1
            day -= timedelta(days=1)
            continue
        counts.successful_requests += 1
        raw_by_id.update(raw_map)
        snapshot_id = sync._record_response(f"fixtures-{day.isoformat()}", response)
        sync.connection.commit()
        accepted = cast(list[PitchApiFixture], sync._calendar_rows(rows, snapshot_id, day, counts))
        counts.fetched += len(accepted)
        for obs, fixture_id in _ingest(
            sync,
            accepted,
            snapshot_id,
            counts,
        ):
            resolved_batch[obs.provider_match_id] = (obs, fixture_id)
        sync.connection.commit()
        day -= timedelta(days=1)
    return resolved_batch, raw_by_id, skipped_out_of_window


def _with_result(
    obs: PitchApiFixture,
    response: SoccervitalResponse,
    status_text: str,
    home_score: int | None,
    away_score: int | None,
) -> PitchApiFixture | None:
    """``obs`` updated from a result page; None when its status is not recognised."""
    mapped = map_status(status_text)
    if mapped is None:
        return None
    status, basis, minute, added = mapped
    if status == "FINISHED" and (home_score is None or away_score is None):
        basis = "UNKNOWN"
    return replace(
        obs,
        status=status,
        provider_status=status_text.strip(),
        home_score=home_score,
        away_score=away_score,
        minute=minute,
        added_time=added,
        source_updated_at=None,
        observed_at=response.fetched_at,
        result_score_basis=basis,
    )


def _refresh_match_results(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    resolved_batch: dict[str, tuple[PitchApiFixture, UUID | None]],
    *,
    limit: int,
    counts: SyncCounts,
) -> int:
    refreshed = 0
    for obs, _fixture_id in resolved_batch.values():
        if refreshed >= limit:
            break
        if obs.status not in {"LIVE", "HALF_TIME", "INTERRUPTED", "FINISHED"}:
            continue
        sync.pacer.wait()
        counts.attempted_requests += 1
        try:
            response = client.fetch_match_result(obs.provider_match_id)
            status_text, home_score, away_score = parse_match_result_html(
                response.raw.decode("utf-8", errors="replace")
            )
        except (ProviderFetchError, ValueError):
            counts.failed += 1
            continue
        counts.successful_requests += 1
        snapshot_id = sync._record_response(f"result-{obs.provider_match_id}", response)
        updated = _with_result(obs, response, status_text, home_score, away_score)
        if updated is None:
            counts.failed += 1
            sync.connection.commit()
            continue
        _ingest(
            sync,
            (updated,),
            snapshot_id,
            counts,
        )
        sync.connection.commit()
        refreshed += 1
    return refreshed


def _resolve_event_params(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    obs: PitchApiFixture,
    raw_row: SoccervitalLivescoreRow | None,
    counts: SyncCounts,
) -> tuple[str, str] | None:
    if raw_row is not None and raw_row.home_team_id:
        return obs.provider_match_id, raw_row.home_team_id
    origin = sync.connection.execute(
        """SELECT provider_home_team_id FROM football.product_provider_fixture_observations
            WHERE provider_code = %s AND provider_match_id = %s
              AND provider_home_team_id IS NOT NULL
            ORDER BY observed_at DESC, observation_id DESC LIMIT 1""",
        (FEED_ORIGIN[PROVIDER], obs.provider_match_id),
    ).fetchone()
    if origin is not None:
        # The site's team IDs are the origin provider's, so no match page is needed.
        return obs.provider_match_id, str(origin[0])
    if raw_row is None or not raw_row.detail_url:
        return None
    sync.pacer.wait()
    counts.attempted_requests += 1
    try:
        page = client.fetch_match_page(raw_row.detail_url)
    except (ProviderFetchError, ValueError):
        counts.failed += 1
        return None
    counts.successful_requests += 1
    sync._record_response(f"match-page-{obs.provider_match_id}", page)
    sync.connection.commit()
    static_id, home_team_id = parse_match_page_params(page.raw.decode("utf-8", errors="replace"))
    if not static_id or not home_team_id:
        return None
    return static_id, home_team_id


@dataclass(slots=True)
class _EventTelemetry:
    """Lightweight per-run event-fetch telemetry (no response bodies or secrets)."""

    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    operation: str = "loadscorenew.php"
    requests: int = 0
    http_statuses: Counter[str] = field(default_factory=Counter)
    duration_ms_total: int = 0
    duration_ms_max: int = 0
    matches_eligible: int = 0
    matches_requested: int = 0
    matches_returned_with_events: int = 0
    matches_returned_empty: int = 0
    events_returned: int = 0
    resources_inserted: int = 0
    resources_updated: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    error_categories: Counter[str] = field(default_factory=Counter)

    def to_dict(self) -> dict[str, object]:
        return {
            "timestamp": self.timestamp,
            "operation": self.operation,
            "requests": self.requests,
            "http_statuses": dict(self.http_statuses),
            "duration_ms_total": self.duration_ms_total,
            "duration_ms_max": self.duration_ms_max,
            "matches_eligible": self.matches_eligible,
            "matches_requested": self.matches_requested,
            "matches_returned_with_events": self.matches_returned_with_events,
            "matches_returned_empty": self.matches_returned_empty,
            "events_returned": self.events_returned,
            "resources_inserted": self.resources_inserted,
            "resources_updated": self.resources_updated,
            "skipped": dict(self.skipped),
            "error_categories": dict(self.error_categories),
        }


_EVENT_ELIGIBLE_STATUSES = frozenset({"LIVE", "HALF_TIME", "INTERRUPTED", "FINISHED"})


def _latest_event_fetch_times(
    sync: OperationalProviderSync,
    provider_match_ids: Sequence[str],
) -> dict[str, datetime]:
    """Return latest NORMALIZED_EVENTS last_fetched_at per provider_match_id (one query)."""
    if not provider_match_ids:
        return {}
    try:
        rows = sync.connection.execute(
            """SELECT provider_match_id, max(last_fetched_at)
                 FROM football.product_provider_resource_observations
                WHERE provider_code = %s
                  AND resource_type = 'NORMALIZED_EVENTS'
                  AND provider_match_id = ANY(%s)
                GROUP BY provider_match_id""",
            (PROVIDER, list(provider_match_ids)),
        ).fetchall()
    except Exception:
        return {}
    result: dict[str, datetime] = {}
    if not isinstance(rows, Sequence):
        return result
    for row in rows:
        if (
            isinstance(row, tuple)
            and len(row) == 2
            and isinstance(row[0], str)
            and isinstance(row[1], datetime)
        ):
            result[row[0]] = row[1]
    return result


def _prioritize_event_candidates(
    sync: OperationalProviderSync,
    resolved_batch: dict[str, tuple[PitchApiFixture, UUID | None]],
    *,
    telemetry: _EventTelemetry | None = None,
) -> list[tuple[PitchApiFixture, UUID | None]]:
    """Order eligible matches: never-fetched first, then stalest last_fetched_at, then kickoff."""
    eligible: list[tuple[PitchApiFixture, UUID | None]] = []
    for obs, fixture_id in resolved_batch.values():
        if obs.status not in _EVENT_ELIGIBLE_STATUSES:
            if telemetry is not None:
                telemetry.skipped["not_in_play"] += 1
            continue
        eligible.append((obs, fixture_id))
    if telemetry is not None:
        telemetry.matches_eligible += len(eligible)
    if len(eligible) <= 1:
        return eligible
    last_fetched = _latest_event_fetch_times(
        sync, [obs.provider_match_id for obs, _fid in eligible]
    )
    epoch = datetime.min.replace(tzinfo=UTC)
    eligible.sort(
        key=lambda item: (
            item[0].provider_match_id in last_fetched,
            last_fetched.get(item[0].provider_match_id, epoch),
            item[0].kickoff_at,
            item[0].provider_match_id,
        )
    )
    return eligible


def _record_event_error(
    telemetry: _EventTelemetry | None,
    started_req: float,
    exc: BaseException,
    *,
    skipped: bool = False,
) -> None:
    if telemetry is None:
        return
    elapsed_ms = int((monotonic() - started_req) * 1000)
    telemetry.duration_ms_total += elapsed_ms
    telemetry.duration_ms_max = max(telemetry.duration_ms_max, elapsed_ms)
    if isinstance(exc, SoccervitalFetchError):
        status = str(exc.http_status) if exc.http_status is not None else "unknown"
        telemetry.http_statuses[status] += 1
        telemetry.error_categories[exc.category] += 1
    else:
        telemetry.error_categories[type(exc).__name__] += 1
    if skipped:
        telemetry.skipped["fetch_error"] += 1


def _record_event_success(
    telemetry: _EventTelemetry | None,
    client: SoccervitalClient,
    started_req: float,
    event_count: int,
    norm_rowcount: int,
) -> None:
    if telemetry is None:
        return
    elapsed_ms = int((monotonic() - started_req) * 1000)
    status = str(getattr(client, "last_http_status", 200) or 200)
    telemetry.http_statuses[status] += 1
    telemetry.duration_ms_total += elapsed_ms
    telemetry.duration_ms_max = max(telemetry.duration_ms_max, elapsed_ms)
    telemetry.events_returned += event_count
    if event_count > 0:
        telemetry.matches_returned_with_events += 1
    else:
        telemetry.matches_returned_empty += 1
    if norm_rowcount == 1:
        telemetry.resources_inserted += 1
    else:
        telemetry.resources_updated += 1


def _sync_match_events(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    resolved_batch: dict[str, tuple[PitchApiFixture, UUID | None]],
    raw_by_id: dict[str, SoccervitalLivescoreRow],
    *,
    limit: int,
    counts: SyncCounts,
    telemetry: _EventTelemetry | None = None,
) -> int:
    candidates = _prioritize_event_candidates(sync, resolved_batch, telemetry=telemetry)
    stored = 0
    for idx, (obs, fixture_id) in enumerate(candidates):
        if stored >= limit:
            if telemetry is not None:
                telemetry.skipped["limit_reached"] += len(candidates) - idx
            break
        raw_row = raw_by_id.get(obs.provider_match_id)
        params = _resolve_event_params(sync, client, obs, raw_row, counts)
        if params is None:
            if telemetry is not None:
                telemetry.skipped["missing_home_team_id"] += 1
            continue
        static_id, home_team_id = params
        sync.pacer.wait()
        counts.attempted_requests += 1
        started_req = monotonic()
        if telemetry is not None:
            telemetry.requests += 1
            telemetry.matches_requested += 1
        try:
            response = client.fetch_match_events(
                static_id,
                home_team_id,
                referer=raw_row.detail_url if raw_row else None,
            )
        except SoccervitalRefusedError as exc:
            _record_event_error(telemetry, started_req, exc)
            raise
        except (ProviderFetchError, ValueError) as exc:
            counts.failed += 1
            _record_event_error(telemetry, started_req, exc, skipped=True)
            continue
        counts.successful_requests += 1
        snapshot_id = sync._record_response(f"events-{obs.provider_match_id}", response)
        raw_events = [
            {k: v for k, v in ev.items() if k != "observed_at"} for ev in normalize_events(response)
        ]
        normalized_payload = normalize_events_payload(
            response,
            provider_match_id=obs.provider_match_id,
            home_team_id=obs.provider_home_team_id,
            away_team_id=obs.provider_away_team_id,
        )
        sync._store_resource(
            obs.provider_match_id,
            fixture_id,
            "EVENTS",
            raw_events,
            response,
            snapshot_id,
            eligibility="ELIGIBLE",
        )
        norm_rowcount = sync._store_resource(
            obs.provider_match_id,
            fixture_id,
            "NORMALIZED_EVENTS",
            normalized_payload,
            response,
            snapshot_id,
            eligibility="ELIGIBLE",
        )
        _record_event_success(
            telemetry, client, started_req, len(normalized_payload.get("events", [])), norm_rowcount
        )
        sync.connection.commit()
        stored += 1
    return stored


def sync_soccervital(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    from_date: date,
    through_date: date,
    *,
    mode: str = "all",
    details_limit: int = 10,
    live_details_limit: int = 10,
) -> dict[str, object]:
    """Synchronize SoccerVital fixtures, results, and timed events into V3 storage."""
    if mode not in VALID_SYNC_MODES:
        raise ValueError(f"Unsupported SoccerVital sync mode: {mode}")
    if through_date < from_date or (through_date - from_date).days > 366:
        raise ValueError("SoccerVital sync date range must be ordered and at most 367 days")
    if not 0 <= details_limit <= 100 or not 0 <= live_details_limit <= 100:
        raise ValueError("details limits must be between 0 and 100")

    require_provider_permission(sync.connection, PROVIDER)
    today = datetime.now(UTC).date()
    counts = SyncCounts()
    resolved_batch, raw_by_id, skipped_out_of_window = _sync_fixtures_window(
        sync, client, from_date, through_date, today=today, counts=counts
    )
    results_refreshed = 0
    if mode in {"all", "results"} and details_limit > 0:
        results_refreshed = _refresh_match_results(
            sync, client, resolved_batch, limit=details_limit, counts=counts
        )
    events_stored = 0
    event_telemetry = _EventTelemetry()
    if mode in {"all", "events"} and details_limit > 0:
        events_stored = _sync_match_events(
            sync,
            client,
            resolved_batch,
            raw_by_id,
            limit=details_limit,
            counts=counts,
            telemetry=event_telemetry,
        )
    summary = counts.to_dict()
    summary.update(
        {
            "provider": PROVIDER,
            "mode": mode,
            "skipped_out_of_window": skipped_out_of_window,
            "results_refreshed": results_refreshed,
            "events_stored": events_stored,
            "event_telemetry": event_telemetry.to_dict(),
        }
    )
    return summary


def _merge_scoresgo_deltas(
    rows: tuple[SoccervitalLivescoreRow, ...],
    deltas: tuple[dict[str, str], ...],
) -> tuple[SoccervitalLivescoreRow, ...]:
    by_id = {delta["fixture_id"]: delta for delta in deltas if delta.get("fixture_id")}
    if not by_id:
        return rows
    merged: list[SoccervitalLivescoreRow] = []
    for row in rows:
        delta = by_id.get(row.provider_match_id)
        if delta is None:
            merged.append(row)
            continue
        # A status this parser cannot read never replaces the one the live page shows.
        value = delta.get("value", "")
        new_status = value if value and map_status(value) is not None else row.status_text
        raw_score = delta.get("goalsgame", "")
        parts = raw_score.split("-") if "-" in raw_score else []
        if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
            row = replace(row, home_score=int(parts[0].strip()), away_score=int(parts[1].strip()))
        merged.append(replace(row, status_text=new_status))
    return tuple(merged)


def _listing_captured(sync: OperationalProviderSync, day: date) -> bool:
    """Whether the full match list for ``day`` (UTC, as the site dates it) is retained."""
    return (
        sync.connection.execute(
            """SELECT 1 FROM football.source_snapshots s
                 JOIN football.providers p ON p.id = s.provider_id AND p.code = %s
                WHERE s.source_identity = %s LIMIT 1""",
            (PROVIDER, f"fixtures-{day.isoformat()}"),
        ).fetchone()
        is not None
    )


def capture_listing(
    sync: OperationalProviderSync, client: SoccervitalClient, counts: SyncCounts
) -> list[tuple[PitchApiFixture, UUID | None]]:
    """Store today's full match list. The site never lists a past day's matches again, so
    this list is what lets the next daily retrieval find every match by its own ID."""
    sync.pacer.wait()
    counts.attempted_requests += 1
    response = client.fetch_livescores(live_only=False)
    counts.successful_requests += 1
    day = response.fetched_at.astimezone(UTC).date()
    raw_rows = parse_livescores_html(
        response.raw.decode("utf-8", errors="replace"), base_url=response.resource_url
    )
    if not raw_rows:
        raise ProviderFetchError("SoccerVital match list held no matches")
    known = known_kickoffs(sync.connection, PROVIDER, [r.provider_match_id for r in raw_rows])
    rows = rows_to_fixtures(raw_rows, response, match_date=day, known_kickoffs=known)
    if len(rows) < len(raw_rows):
        counts.deferred_reasons[UNUSABLE_ROW] = len(raw_rows) - len(rows)
    snapshot_id = sync._record_response(f"fixtures-{day.isoformat()}", response)
    sync.connection.commit()
    counts.fetched += len(rows)
    resolved = _ingest(
        sync,
        rows,
        snapshot_id,
        counts,
    )
    sync.connection.commit()
    return resolved


def _finish_departed_matches(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    still_live: set[str],
    counts: SyncCounts,
) -> tuple[int, list[tuple[PitchApiFixture, UUID | None]]]:
    """Read the result of matches that were in play and have left the live page."""
    finals = 0
    finalized: list[tuple[PitchApiFixture, UUID | None]] = []
    for item in _pending(sync, LIVE_LOOKBACK, in_play_only=True):
        if item.row.provider_match_id in still_live:
            continue
        if finals >= MAX_LIVE_FINALS:
            break
        outcome = _retrieve_result(sync, client, item.row, counts)
        if outcome is not None and outcome[0].status in TERMINAL:
            finals += 1
            if outcome[0].status == "FINISHED":
                finalized.append(outcome)
    return finals, finalized


_LIVE_HEALTH_RESOURCE = "livescores-live"
_LIVE_POLL_INTERVAL = timedelta(seconds=60)
_LIVE_FAILURE_MAX_BACKOFF = timedelta(seconds=900)
_CONFIGURATION_ERROR_CATEGORIES = frozenset({"ACCESS_REFUSED", "CLIENT_ERROR", "TLS_ERROR"})


def _live_failure_backoff(consecutive_failures: int) -> timedelta:
    seconds = min(
        int(_LIVE_FAILURE_MAX_BACKOFF.total_seconds()),
        60 * (2 ** max(0, consecutive_failures - 1)),
    )
    return timedelta(seconds=seconds)


def _classify_live_health(
    *,
    succeeded: bool,
    partial: bool,
    category: str | None,
    consecutive_failures: int,
) -> str:
    if succeeded:
        return "DEGRADED" if partial else "HEALTHY"
    if category in _CONFIGURATION_ERROR_CATEGORIES:
        return "CONFIGURATION_ERROR"
    if consecutive_failures >= 3 or category == "PROVIDER_UNAVAILABLE":
        return "UNAVAILABLE"
    return "DEGRADED"


def _classify_failure_outcome(category: str | None) -> str:
    if category in _CONFIGURATION_ERROR_CATEGORIES:
        return "CONFIGURATION_ERROR"
    if category == "INVALID_RESPONSE":
        return "INVALID_RESPONSE"
    return "PROVIDER_UNAVAILABLE"


def _record_live_health(
    connection: Any,
    *,
    succeeded: bool,
    error: str | None,
    now: datetime,
) -> tuple[int, datetime | None, datetime]:
    """Persist live-poll health in product_provider_refresh_state."""
    next_attempt = now + _LIVE_POLL_INTERVAL
    if succeeded:
        row = None
        try:
            row = connection.execute(
                """INSERT INTO football.product_provider_refresh_state (
                       provider_code, resource_name, last_attempt_at, last_success_at,
                       next_attempt_at, failed_requests, last_error
                   )
                   VALUES (%s, %s, %s, %s, %s, 0, NULL)
                   ON CONFLICT (provider_code, resource_name) DO UPDATE
                   SET last_attempt_at = EXCLUDED.last_attempt_at,
                       last_success_at = EXCLUDED.last_success_at,
                       next_attempt_at = EXCLUDED.next_attempt_at,
                       failed_requests = 0,
                       last_error = NULL
                   RETURNING failed_requests, last_success_at, next_attempt_at""",
                (PROVIDER, _LIVE_HEALTH_RESOURCE, now, now, next_attempt),
            ).fetchone()
            connection.commit()
        except Exception:
            row = None
        if isinstance(row, tuple) and len(row) == 3 and isinstance(row[0], int):
            return row[0], row[1], row[2]
        return 0, now, next_attempt

    sanitized_error = (error or "SoccerVital live fetch failed")[:300]
    row = None
    try:
        current = connection.execute(
            """SELECT failed_requests
               FROM football.product_provider_refresh_state
               WHERE provider_code = %s AND resource_name = %s""",
            (PROVIDER, _LIVE_HEALTH_RESOURCE),
        ).fetchone()
        prev_failures = (
            current[0] if isinstance(current, tuple) and isinstance(current[0], int) else 0
        )
        next_attempt = now + _live_failure_backoff(prev_failures + 1)
        row = connection.execute(
            """INSERT INTO football.product_provider_refresh_state (
                   provider_code, resource_name, last_attempt_at, next_attempt_at,
                   failed_requests, last_error
               )
               VALUES (%s, %s, %s, %s, 1, %s)
               ON CONFLICT (provider_code, resource_name) DO UPDATE
               SET last_attempt_at = EXCLUDED.last_attempt_at,
                   next_attempt_at = EXCLUDED.next_attempt_at,
                   failed_requests = football.product_provider_refresh_state.failed_requests + 1,
                   last_error = EXCLUDED.last_error
               RETURNING failed_requests, last_success_at, next_attempt_at""",
            (PROVIDER, _LIVE_HEALTH_RESOURCE, now, next_attempt, sanitized_error),
        ).fetchone()
        connection.commit()
    except Exception:
        row = None
    if isinstance(row, tuple) and len(row) == 3 and isinstance(row[0], int):
        return row[0], row[1], row[2]
    return 1, None, next_attempt


def run_soccervital_live(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    *,
    live_details_limit: int = 10,
) -> dict[str, object]:
    """Poll SoccerVital live scores (/livescores/live + /scoresgo) through V3 live ordering."""
    if not 0 <= live_details_limit <= 100:
        raise ValueError("live_details_limit must be between 0 and 100")
    require_provider_permission(sync.connection, PROVIDER)
    counts = SyncCounts()
    roster = 0
    attempt_at = datetime.now(UTC)
    try:
        if not _listing_captured(sync, attempt_at.date()):
            roster = len(capture_listing(sync, client, counts))
            sync.pacer.wait()
        counts.attempted_requests += 1
        response = client.fetch_livescores(live_only=True)
        counts.successful_requests += 1
        snapshot_id = sync._record_response("livescores-live", response)
        sync.connection.commit()

        deltas: tuple[dict[str, str], ...] = ()
        delta_failed = False
        try:
            counts.attempted_requests += 1
            deltas = client.fetch_live_scores_delta()
            counts.successful_requests += 1
        except ProviderFetchError:
            counts.failed += 1
            delta_failed = True

        html = response.raw.decode("utf-8", errors="replace")
        parsed_rows = _merge_scoresgo_deltas(
            parse_livescores_html(html, base_url=response.resource_url), deltas
        )
    except ProviderFetchError as exc:
        counts.failed += 1
        http_status = (
            exc.http_status
            if isinstance(exc, SoccervitalFetchError)
            else getattr(client, "last_http_status", None)
        )
        retry_attempts = (
            exc.retry_attempts
            if isinstance(exc, SoccervitalFetchError)
            else getattr(client, "last_retry_attempts", 0)
        )
        category = (
            exc.category
            if isinstance(exc, SoccervitalFetchError)
            else getattr(client, "last_error_category", "PROVIDER_UNAVAILABLE")
        )
        failures, last_success_at, next_attempt_at = _record_live_health(
            sync.connection, succeeded=False, error=str(exc), now=attempt_at
        )
        summary = counts.to_dict()
        summary.update(
            {
                "status": "FAILED",
                "provider": PROVIDER,
                "outcome": _classify_failure_outcome(category),
                "provider_health": _classify_live_health(
                    succeeded=False,
                    partial=False,
                    category=category,
                    consecutive_failures=failures,
                ),
                "issue": str(exc),
                "http_status": http_status,
                "retry_attempts": retry_attempts,
                "consecutive_failures": failures,
                "last_attempt_at": attempt_at.isoformat(),
                "last_success_at": last_success_at.isoformat() if last_success_at else None,
                "next_attempt_at": next_attempt_at.isoformat(),
                "deltas_applied": 0,
                "live_matches": 0,
                "finals_recorded": 0,
                "roster_matches": roster,
                "events_stored": 0,
            }
        )
        return summary

    if parsed_rows and all(map_status(row.status_text) is None for row in parsed_rows):
        msg = "SoccerVital live page shows no status this parser can read"
        _record_live_health(sync.connection, succeeded=False, error=msg, now=attempt_at)
        raise ProviderFetchError(msg)

    today = response.fetched_at.astimezone(UTC).date()
    known = known_kickoffs(sync.connection, PROVIDER, [r.provider_match_id for r in parsed_rows])
    observations = rows_to_fixtures(parsed_rows, response, match_date=today, known_kickoffs=known)
    if len(observations) < len(parsed_rows):
        counts.deferred_reasons[UNUSABLE_ROW] = len(parsed_rows) - len(observations)
    counts.fetched = len(observations)
    resolved = _ingest(
        sync,
        observations,
        snapshot_id,
        counts,
    )
    sync.connection.commit()

    finals, departed_finalized = _finish_departed_matches(
        sync, client, {row.provider_match_id for row in parsed_rows}, counts
    )
    events_stored = 0
    event_telemetry = _EventTelemetry()
    if live_details_limit > 0 and (resolved or departed_finalized):
        resolved_map = {obs.provider_match_id: (obs, fid) for obs, fid in resolved}
        for obs, fid in departed_finalized:
            resolved_map.setdefault(obs.provider_match_id, (obs, fid))
        raw_map = {row.provider_match_id: row for row in parsed_rows}
        events_stored = _sync_match_events(
            sync,
            client,
            resolved_map,
            raw_map,
            limit=live_details_limit,
            counts=counts,
            telemetry=event_telemetry,
        )
    failures, last_success_at, next_attempt_at = _record_live_health(
        sync.connection, succeeded=True, error=None, now=attempt_at
    )
    outcome = (
        "PARTIAL_SUCCESS"
        if delta_failed
        else ("SUCCESS_MATCHES" if observations else "SUCCESS_ZERO_MATCHES")
    )
    summary = counts.to_dict()
    summary.update(
        {
            "status": "COMPLETED",
            "provider": PROVIDER,
            "outcome": outcome,
            "provider_health": _classify_live_health(
                succeeded=True,
                partial=delta_failed,
                category=None,
                consecutive_failures=failures,
            ),
            "http_status": getattr(client, "last_http_status", 200) or 200,
            "retry_attempts": getattr(client, "last_retry_attempts", 0),
            "consecutive_failures": failures,
            "last_attempt_at": attempt_at.isoformat(),
            "last_success_at": (
                last_success_at.isoformat() if last_success_at else attempt_at.isoformat()
            ),
            "next_attempt_at": next_attempt_at.isoformat(),
            "deltas_applied": len(deltas),
            "live_matches": len(observations),
            "finals_recorded": finals,
            "roster_matches": roster,
            "events_stored": events_stored,
            "event_telemetry": event_telemetry.to_dict(),
        }
    )
    return summary


def recover_soccervital_results(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    *,
    limit: int,
    day: date | None = None,
    fixture_id: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
) -> dict[str, object]:
    """Recover SoccerVital results for due exact mappings via the shared recovery engine."""
    require_provider_permission(sync.connection, PROVIDER)
    today = datetime.now(UTC).date()

    def _fetch(target: date) -> SoccervitalResponse:
        if target == today:
            return client.fetch_livescores(live_only=False)
        return client.fetch_schedule_by_date(target, today=today)

    def _normalize(resp: SoccervitalResponse) -> Sequence[PitchApiFixture]:
        if "/livescores/" in resp.resource_url:
            rows = parse_livescores_html(
                resp.raw.decode("utf-8", errors="replace"), base_url=resp.resource_url
            )
            known = known_kickoffs(sync.connection, PROVIDER, [r.provider_match_id for r in rows])
            return rows_to_fixtures(rows, resp, known_kickoffs=known)
        match_date = None
        if "date=" in resp.resource_url:
            from urllib.parse import parse_qs, urlsplit

            raw_dates = parse_qs(urlsplit(resp.resource_url).query).get("date")
            if raw_dates:
                try:
                    match_date = date.fromisoformat(raw_dates[0])
                except ValueError:
                    match_date = None
        rows = parse_schedule_html(
            resp.raw.decode("utf-8", errors="replace"), base_url=resp.resource_url
        )
        known = known_kickoffs(sync.connection, PROVIDER, [r.provider_match_id for r in rows])
        return rows_to_fixtures(rows, resp, match_date=match_date, known_kickoffs=known)

    return recover_provider_results(
        sync,
        _fetch,
        _normalize,
        limit=limit,
        day=day,
        fixture_id=fixture_id,
        fixture_ids=fixture_ids,
        window=window,
        competition_root=competition_root,
        requestable=lambda target: _in_window(target, today),
    )


@dataclass(frozen=True, slots=True)
class _Pending:
    row: PitchApiFixture
    fixture_id: UUID | None
    needs_result: bool
    needs_events: bool


@dataclass(slots=True)
class _Progress:
    examined: set[str] = field(default_factory=set)
    failed: Counter[str] = field(default_factory=Counter)
    discovered: int = 0
    processed: int = 0
    incomplete: int = 0
    events_matches: int = 0
    events: int = 0
    consecutive_failures: int = 0


def _pending(
    sync: OperationalProviderSync, lookback: timedelta, *, in_play_only: bool = False
) -> list[_Pending]:
    """Retained matches that still need a result, events or one later recheck.

    The retained observations are the queue: a finished match leaves it when its final and
    events are stored, so an interrupted run resumes where it stopped.
    """
    rows = sync.connection.execute(
        """WITH latest AS (
               SELECT DISTINCT ON (o.provider_match_id) o.*
                 FROM football.product_provider_fixture_observations o
                WHERE o.provider_code = %(provider)s AND o.provider_match_id ~ '^[0-9]+$'
                  AND o.kickoff_at BETWEEN %(now)s::timestamptz - %(lookback)s AND %(now)s
                ORDER BY o.provider_match_id, o.last_fetched_at DESC, o.observed_at DESC,
                         o.observation_id DESC),
           state AS (
               SELECT latest.*,
                      canonical_status = ANY(%(terminal)s) AS terminal,
                      canonical_status = 'FINISHED' AND NOT EXISTS (
                          SELECT 1 FROM football.product_provider_resource_observations r
                           WHERE r.provider_code = %(provider)s
                             AND r.provider_match_id = latest.provider_match_id
                             AND r.resource_type = 'NORMALIZED_EVENTS'
                             AND r.last_fetched_at >= latest.observed_at) AS events_missing,
                      canonical_status = 'FINISHED'
                          AND kickoff_at > %(now)s::timestamptz - %(recheck_window)s
                          AND last_fetched_at < observed_at + %(recheck_after)s
                          AND observed_at < %(now)s::timestamptz - %(recheck_after)s AS recheck
                 FROM latest)
           SELECT provider_match_id, provider_competition_id, provider_home_team_id,
                  provider_away_team_id, provider_home_team_name, provider_away_team_name,
                  kickoff_at, canonical_status, provider_status, home_score, away_score,
                  match_minute, added_time, observed_at, provider_competition_name,
                  result_score_basis, canonical_fixture_id,
                  (NOT terminal OR recheck) AS needs_result, events_missing
             FROM state
            WHERE CASE WHEN %(in_play)s
                       THEN canonical_status IN ('LIVE', 'HALF_TIME', 'INTERRUPTED')
                       ELSE events_missing OR recheck
                            OR (NOT terminal AND kickoff_at <= %(now)s::timestamptz - %(shortest)s)
                  END
            ORDER BY kickoff_at, provider_match_id""",
        {
            "provider": PROVIDER,
            "now": datetime.now(UTC),
            "lookback": lookback,
            "terminal": sorted(TERMINAL),
            "recheck_window": RECHECK_WINDOW,
            "recheck_after": RECHECK_AFTER,
            "shortest": SHORTEST_MATCH,
            "in_play": in_play_only,
        },
    ).fetchall()
    sync.connection.commit()
    return [_pending_item(row) for row in rows]


def _pending_item(row: tuple[Any, ...]) -> _Pending:
    fixture = PitchApiFixture(
        provider_match_id=row[0],
        provider_competition_id=row[1],
        provider_home_team_id=row[2],
        provider_away_team_id=row[3],
        home_team_name=row[4],
        away_team_name=row[5],
        kickoff_at=row[6],
        status=row[7],
        provider_status=row[8] or "",
        home_score=row[9],
        away_score=row[10],
        minute=row[11],
        added_time=row[12],
        period=None,
        source_updated_at=None,
        observed_at=row[13],
        provider_competition_name=row[14],
        result_score_basis=row[15],
    )
    return _Pending(fixture, row[16], bool(row[17]), bool(row[18]))


def _retrieve_result(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    row: PitchApiFixture,
    counts: SyncCounts,
) -> tuple[PitchApiFixture, UUID | None] | None:
    """Fetch and store one match result by its own ID; None when the fetch failed."""
    sync.pacer.wait()
    counts.attempted_requests += 1
    try:
        response = client.fetch_match_result(row.provider_match_id)
        status_text, home, away = parse_match_result_html(
            response.raw.decode("utf-8", errors="replace")
        )
    except SoccervitalRefusedError:
        raise
    except (ProviderFetchError, ValueError):
        return None
    counts.successful_requests += 1
    updated = _with_result(row, response, status_text, home, away)
    if updated is None:
        return None
    if updated.status == "FINISHED" and (home is None or away is None):
        return None  # A final without a score is incomplete evidence.
    snapshot_id = sync._record_response(f"result-{row.provider_match_id}", response)
    resolved = _ingest(
        sync,
        (updated,),
        snapshot_id,
        counts,
    )
    sync.connection.commit()
    return resolved[0] if resolved else None


def run_post_match(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    *,
    time_budget: timedelta = timedelta(hours=3),
) -> dict[str, object]:
    """Retrieve the previous matchday's finished matches across every listed competition.

    Stores today's match list first, then reads each earlier match by its own ID: the
    result until it is final, its events, and one later recheck. Matches still unfinished
    stay pending for the next run.
    """
    require_provider_permission(sync.connection, PROVIDER)
    counts = SyncCounts()
    progress = _Progress()
    event_telemetry = _EventTelemetry()
    started = monotonic()
    roster = capture_listing(sync, client, counts)
    work = _pending(sync, CARRY_FORWARD)
    progress.discovered = len(work)
    stopped: str | None = None
    for item in work:
        if monotonic() - started > time_budget.total_seconds():
            stopped = "TIME_BUDGET"
            break
        if progress.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            stopped = "SOURCE_UNAVAILABLE"
            break
        require_provider_permission(sync.connection, PROVIDER)
        try:
            _retrieve_match(sync, client, item, counts, progress, telemetry=event_telemetry)
        except SoccervitalRefusedError:
            stopped = "ACCESS_REFUSED"
            break
    remaining = _pending(sync, CARRY_FORWARD)
    if stopped is not None:
        counts.failed += 1
        counts.failure_reasons[stopped] = counts.failure_reasons.get(stopped, 0) + 1
    matchdays = sorted({item.row.kickoff_at.astimezone(UTC).date() for item in work})
    return {
        **counts.to_dict(),
        "provider": PROVIDER,
        "mode": "post_match",
        # A stopped run is recorded as failed, so the schedule resumes it the same day.
        "status": "COMPLETED" if stopped is None else "COMPLETED_WITH_ERRORS",
        "issue": None if stopped is None else f"{_STOPPED[stopped]}; {len(remaining)} matches wait",
        "stopped": stopped,
        "roster_matches": len(roster),
        "matchday": (datetime.now(UTC).date() - timedelta(days=1)).isoformat(),
        "matchdays_examined": [day.isoformat() for day in matchdays],
        "competitions_examined": len(progress.examined),
        "competitions_failed": dict(progress.failed),
        "matches_discovered": progress.discovered,
        "matches_processed": progress.processed,
        "matches_incomplete": progress.incomplete,
        "matches_failed": sum(progress.failed.values()),
        "events_matches": progress.events_matches,
        "events_stored": progress.events,
        "event_telemetry": event_telemetry.to_dict(),
        # The site publishes no lineups or match statistics.
        "statistics_stored": 0,
        "backlog": len(remaining),
        "oldest_pending_kickoff": (remaining[0].row.kickoff_at.isoformat() if remaining else None),
        "expired_matches": _expired(sync),
    }


def _retrieve_match(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    item: _Pending,
    counts: SyncCounts,
    progress: _Progress,
    *,
    telemetry: _EventTelemetry | None = None,
) -> None:
    competition = item.row.provider_competition_name or item.row.provider_competition_id
    progress.examined.add(competition)
    row, fixture_id = item.row, item.fixture_id
    if item.needs_result:
        result = _retrieve_result(sync, client, row, counts)
        if result is None:
            progress.failed[competition] += 1
            progress.consecutive_failures += 1
            return
        row, fixture_id = result
        progress.consecutive_failures = 0
        if row.status not in TERMINAL:
            progress.incomplete += 1
            return
    if row.status == "FINISHED":
        failed_before = counts.failed
        stored = _sync_match_events(
            sync,
            client,
            {row.provider_match_id: (row, fixture_id)},
            {},
            limit=1,
            counts=counts,
            telemetry=telemetry,
        )
        if not stored:
            # The match stays pending for its events.
            if counts.failed == failed_before:  # no known home team to ask for them with
                progress.incomplete += 1
                return
            counts.failed = failed_before  # counted per match
            progress.failed[competition] += 1
            progress.consecutive_failures += 1
            return
        progress.consecutive_failures = 0
        progress.events_matches += 1
        progress.events += _event_count(sync, row.provider_match_id)
    progress.processed += 1


def _event_count(sync: OperationalProviderSync, native_id: str) -> int:
    row = sync.connection.execute(
        """SELECT jsonb_array_length(payload->'events')
             FROM football.product_provider_resource_observations
            WHERE provider_code = %s AND provider_match_id = %s
              AND resource_type = 'NORMALIZED_EVENTS'
            ORDER BY last_fetched_at DESC, observed_at DESC LIMIT 1""",
        (PROVIDER, native_id),
    ).fetchone()
    return int(row[0]) if row else 0


def _expired(sync: OperationalProviderSync) -> int:
    """Matches that never reached a terminal status before the carry-forward window ended."""
    row = sync.connection.execute(
        """SELECT count(*) FROM (
               SELECT DISTINCT ON (provider_match_id) canonical_status
                 FROM football.product_provider_fixture_observations
                WHERE provider_code = %s AND provider_match_id ~ '^[0-9]+$'
                  AND kickoff_at BETWEEN %s AND %s
                ORDER BY provider_match_id, last_fetched_at DESC, observed_at DESC) latest
            WHERE canonical_status <> ALL(%s)""",
        (
            PROVIDER,
            datetime.now(UTC) - 4 * CARRY_FORWARD,
            datetime.now(UTC) - CARRY_FORWARD,
            sorted(TERMINAL),
        ),
    ).fetchone()
    return int(row[0]) if row else 0
