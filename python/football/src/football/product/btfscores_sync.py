"""BTFScores operational synchronization, live delta polling, and match events."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import cast
from uuid import UUID

from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.provider_admission import require_provider_permission
from football.product.result_recovery import recover_provider_results
from football.providers.base import ProviderFetchError
from football.providers.btfscores import (
    BTFScoresClient,
    BTFScoresRefusedError,
    BTFScoresResponse,
    parse_live_delta_json,
    parse_match_detail_html,
    parse_schedule_html,
)
from football.providers.normalization.btfscores import normalize_events, rows_to_fixtures
from football.providers.pitchapi import PitchApiFixture

PROVIDER = "btfscores"
VALID_SYNC_MODES = ("all", "fixtures", "results", "events")
_PAST_DAYS = -7
_FUTURE_DAYS = 7
MAX_CONSECUTIVE_FAILURES = 8
TERMINAL = frozenset({"FINISHED", "AWARDED", "CANCELLED", "ABANDONED", "POSTPONED"})


@dataclass(frozen=True, slots=True)
class BTFScoresLiveSummary:
    provider: str
    polls: int
    deltas_applied: int
    events_stored: int
    stopped_reason: str
    counts: dict[str, int]


def _in_window(day: date, today: date) -> bool:
    offset = (day - today).days
    return _PAST_DAYS <= offset <= _FUTURE_DAYS


def _ingest(
    sync: OperationalProviderSync,
    rows: Sequence[PitchApiFixture],
    snapshot_id: UUID,
    counts: SyncCounts,
) -> list[tuple[PitchApiFixture, UUID | None]]:
    """Resolve against canonical fixtures first; never create duplicates."""
    resolved = sync._ingest_observations(
        rows,
        snapshot_id,
        counts,
        create_missing=True,
        defer_identity_conflicts=True,
    )
    return cast(list[tuple[PitchApiFixture, UUID | None]], resolved)


def _sync_day(
    sync: OperationalProviderSync,
    client: BTFScoresClient,
    day: date,
    counts: SyncCounts,
) -> list[tuple[PitchApiFixture, UUID | None]]:
    sync.pacer.wait()
    counts.attempted_requests += 1
    response: BTFScoresResponse = client.fetch_day(day)
    counts.successful_requests += 1
    rows = parse_schedule_html(response.raw.decode("utf-8", errors="replace"))
    fixtures = rows_to_fixtures(rows, response)
    snapshot_id = sync._record_response(f"day-{day.isoformat()}", response)
    resolved = _ingest(sync, fixtures, snapshot_id, counts)
    sync.connection.commit()
    return resolved


def recover_btfscores_results(
    sync: OperationalProviderSync,
    client: BTFScoresClient,
    *,
    limit: int,
    day: date | None = None,
    fixture_id: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
) -> dict[str, object]:
    """Recover BTFScores results for due mappings via the shared recovery engine."""
    require_provider_permission(sync.connection, PROVIDER)
    today = datetime.now(UTC).date()

    def _normalize(response: BTFScoresResponse) -> Sequence[PitchApiFixture]:
        rows = parse_schedule_html(response.raw.decode("utf-8", errors="replace"))
        return rows_to_fixtures(rows, response)

    return recover_provider_results(
        sync,
        client.fetch_day,
        _normalize,
        limit=limit,
        day=day,
        fixture_id=fixture_id,
        fixture_ids=fixture_ids,
        window=window,
        competition_root=competition_root,
        requestable=lambda target: _in_window(target, today),
    )


def _sync_match_events(
    sync: OperationalProviderSync,
    client: BTFScoresClient,
    resolved: Sequence[tuple[PitchApiFixture, UUID | None]],
    *,
    limit: int,
    counts: SyncCounts,
) -> int:
    stored = 0
    for obs, fixture_id in resolved:
        if stored >= limit:
            break
        if fixture_id is None or obs.status not in {"LIVE", "HALF_TIME", "FINISHED"}:
            continue
        sync.pacer.wait()
        counts.attempted_requests += 1
        try:
            response = client.fetch_match_detail(obs.provider_match_id)
            detail = parse_match_detail_html(
                obs.provider_match_id, response.raw.decode("utf-8", errors="replace")
            )
        except (ProviderFetchError, ValueError):
            counts.failed += 1
            continue
        counts.successful_requests += 1
        if not detail.has_detail and not detail.events:
            continue
        payload = normalize_events(detail, response)
        sync._store_resource(
            fixture_id,
            "EVENTS",
            payload,
            observed_at=response.observed_at,
            provider_match_id=obs.provider_match_id,
        )
        sync.connection.commit()
        stored += 1
    return stored


def sync_btfscores(
    sync: OperationalProviderSync,
    client: BTFScoresClient,
    from_date: date,
    through_date: date,
    *,
    mode: str = "all",
    details_limit: int = 10,
) -> dict[str, object]:
    """Synchronize BTFScores fixtures, results, and match events."""
    if mode not in VALID_SYNC_MODES:
        raise ValueError(f"Unsupported BTFScores sync mode: {mode}")
    if through_date < from_date or (through_date - from_date).days > 366:
        raise ValueError("BTFScores sync date range must be ordered and at most 367 days")
    if not 0 <= details_limit <= 100:
        raise ValueError("details_limit must be between 0 and 100")

    require_provider_permission(sync.connection, PROVIDER)
    today = datetime.now(UTC).date()
    counts = SyncCounts()
    skipped_out_of_window = 0
    all_resolved: list[tuple[PitchApiFixture, UUID | None]] = []

    current = from_date
    while current <= through_date:
        if not _in_window(current, today):
            skipped_out_of_window += 1
            current += timedelta(days=1)
            continue
        try:
            resolved = _sync_day(sync, client, current, counts)
            all_resolved.extend(resolved)
        except BTFScoresRefusedError:
            raise
        except ProviderFetchError:
            counts.failed += 1
        current += timedelta(days=1)

    events_stored = 0
    if mode in {"all", "events"} and details_limit > 0 and all_resolved:
        events_stored = _sync_match_events(
            sync, client, all_resolved, limit=details_limit, counts=counts
        )

    summary = counts.to_dict()
    summary.update(
        {
            "provider": PROVIDER,
            "mode": mode,
            "skipped_out_of_window": skipped_out_of_window,
            "events_stored": events_stored,
        }
    )
    return summary


def _poll_live_once(
    sync: OperationalProviderSync,
    client: BTFScoresClient,
    *,
    today: date,
    poll_index: int,
    last_ts: int,
    details_limit: int,
    counts: SyncCounts,
) -> tuple[int, int, int]:
    if poll_index == 0:
        resolved = _sync_day(sync, client, today, counts)
        events = (
            _sync_match_events(sync, client, resolved, limit=details_limit, counts=counts)
            if details_limit > 0 and resolved
            else 0
        )
        return last_ts, 0, events

    sync.pacer.wait()
    counts.attempted_requests += 1
    response = client.fetch_live_delta(today, last_ts)
    counts.successful_requests += 1
    next_ts = int(response.fetched_at.timestamp())
    rows = parse_live_delta_json(response.raw.decode("utf-8", errors="replace"))
    if not rows:
        return next_ts, 0, 0
    fixtures = rows_to_fixtures(rows, response)
    snapshot_id = sync._record_response(f"delta-{next_ts}", response)
    resolved = _ingest(sync, fixtures, snapshot_id, counts)
    sync.connection.commit()
    events = (
        _sync_match_events(sync, client, resolved, limit=details_limit, counts=counts)
        if details_limit > 0 and resolved
        else 0
    )
    return next_ts, len(fixtures), events


def sync_btfscores_live(
    sync: OperationalProviderSync,
    client: BTFScoresClient,
    *,
    max_polls: int = 1,
    poll_interval_seconds: float = 30.0,
    time_budget_seconds: float = 300.0,
    details_limit: int = 5,
) -> BTFScoresLiveSummary:
    """Poll BTFScores daily schedule + live delta endpoint with stale-update protection."""
    require_provider_permission(sync.connection, PROVIDER)
    counts = SyncCounts()
    today = datetime.now(UTC).date()
    started = monotonic()
    last_ts = int(datetime.now(UTC).timestamp())
    polls = 0
    deltas_applied = 0
    events_stored = 0
    consecutive_failures = 0
    stopped_reason = "COMPLETED"

    while polls < max_polls:
        if polls > 0 and (monotonic() - started) >= time_budget_seconds:
            stopped_reason = "TIME_BUDGET"
            break
        try:
            last_ts, applied, events = _poll_live_once(
                sync,
                client,
                today=today,
                poll_index=polls,
                last_ts=last_ts,
                details_limit=details_limit,
                counts=counts,
            )
            deltas_applied += applied
            events_stored += events
            consecutive_failures = 0
        except BTFScoresRefusedError:
            stopped_reason = "ACCESS_REFUSED"
            break
        except ProviderFetchError:
            counts.failed += 1
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                stopped_reason = "SOURCE_UNAVAILABLE"
                break
        polls += 1
        if polls < max_polls and poll_interval_seconds > 0:
            sync.pacer.sleep(poll_interval_seconds)

    return BTFScoresLiveSummary(
        provider=PROVIDER,
        polls=polls,
        deltas_applied=deltas_applied,
        events_stored=events_stored,
        stopped_reason=stopped_reason,
        counts=counts.to_dict(),
    )
