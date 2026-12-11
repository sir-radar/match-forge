"""SoccerVital operational synchronization, live polling, timed events, and result recovery."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.provider_admission import require_provider_permission
from football.product.result_recovery import recover_provider_results
from football.providers.base import ProviderFetchError
from football.providers.normalization.soccervital import (
    _map_status,
    normalize_events,
    normalize_events_payload,
    normalize_livescores,
    normalize_schedule,
)
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccervital import (
    SoccervitalClient,
    SoccervitalLivescoreRow,
    SoccervitalResponse,
    parse_livescores_html,
    parse_match_page_params,
    parse_match_result_html,
)

PROVIDER = "soccervital"
VALID_SYNC_MODES = ("all", "fixtures", "results", "events")
_PAST_DAYS = -30
_FUTURE_DAYS = 2


def _in_window(day: date, today: date) -> bool:
    offset = (day - today).days
    return _PAST_DAYS <= offset <= _FUTURE_DAYS


def _fetch_day_listing(
    client: SoccervitalClient, day: date, today: date
) -> tuple[SoccervitalResponse, Sequence[PitchApiFixture], dict[str, SoccervitalLivescoreRow]]:
    if day == today:
        response = client.fetch_livescores(live_only=False)
        html = response.raw.decode("utf-8", errors="replace")
        raw_rows = parse_livescores_html(html, base_url=response.resource_url)
        rows = normalize_livescores(response, match_date=day)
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
            response, rows, raw_map = _fetch_day_listing(client, day, today)
        except ProviderFetchError:
            counts.failed += 1
            day -= timedelta(days=1)
            continue
        counts.successful_requests += 1
        raw_by_id.update(raw_map)
        snapshot_id = sync._record_response(f"fixtures-{day.isoformat()}", response)
        sync.connection.commit()
        accepted = sync._calendar_rows(rows, snapshot_id, day, counts)
        counts.fetched += len(accepted)
        for obs, fixture_id in sync._ingest_observations(
            accepted, snapshot_id, counts, defer_identity_conflicts=True
        ):
            resolved_batch[obs.provider_match_id] = (obs, fixture_id)
        sync.connection.commit()
        day -= timedelta(days=1)
    return resolved_batch, raw_by_id, skipped_out_of_window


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
        status, basis, minute, added = _map_status(status_text)
        if status == "FINISHED" and (home_score is None or away_score is None):
            basis = "UNKNOWN"
        updated = replace(
            obs,
            status=status,
            provider_status=status_text.strip(),
            home_score=home_score,
            away_score=away_score,
            minute=minute,
            added_time=added,
            source_updated_at=response.fetched_at,
            observed_at=response.fetched_at,
            result_score_basis=basis,
        )
        sync._ingest_observations((updated,), snapshot_id, counts, create_missing=False)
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


def _sync_match_events(
    sync: OperationalProviderSync,
    client: SoccervitalClient,
    resolved_batch: dict[str, tuple[PitchApiFixture, UUID | None]],
    raw_by_id: dict[str, SoccervitalLivescoreRow],
    *,
    limit: int,
    counts: SyncCounts,
) -> int:
    stored = 0
    for obs, fixture_id in resolved_batch.values():
        if stored >= limit:
            break
        if obs.status not in {"LIVE", "HALF_TIME", "INTERRUPTED", "FINISHED"}:
            continue
        raw_row = raw_by_id.get(obs.provider_match_id)
        params = _resolve_event_params(sync, client, obs, raw_row, counts)
        if params is None:
            continue
        static_id, home_team_id = params
        sync.pacer.wait()
        counts.attempted_requests += 1
        try:
            response = client.fetch_match_events(
                static_id,
                home_team_id,
                referer=raw_row.detail_url if raw_row else None,
            )
        except (ProviderFetchError, ValueError):
            counts.failed += 1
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
        sync._store_resource(
            obs.provider_match_id,
            fixture_id,
            "NORMALIZED_EVENTS",
            normalized_payload,
            response,
            snapshot_id,
            eligibility="ELIGIBLE",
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
    if mode in {"all", "events"} and details_limit > 0:
        events_stored = _sync_match_events(
            sync, client, resolved_batch, raw_by_id, limit=details_limit, counts=counts
        )
    summary = counts.to_dict()
    summary.update(
        {
            "provider": PROVIDER,
            "mode": mode,
            "skipped_out_of_window": skipped_out_of_window,
            "results_refreshed": results_refreshed,
            "events_stored": events_stored,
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
        new_status = delta.get("value") or row.status_text
        raw_score = delta.get("goalsgame", "")
        parts = raw_score.split("-") if "-" in raw_score else []
        if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
            h, a = int(parts[0].strip()), int(parts[1].strip())
        else:
            h, a = row.home_score, row.away_score
        merged.append(replace(row, status_text=new_status, home_score=h, away_score=a))
    return tuple(merged)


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
    counts.attempted_requests += 1
    response = client.fetch_livescores(live_only=True)
    counts.successful_requests += 1
    snapshot_id = sync._record_response("livescores-live", response)
    sync.connection.commit()

    deltas: tuple[dict[str, str], ...] = ()
    try:
        counts.attempted_requests += 1
        deltas = client.fetch_live_scores_delta()
        counts.successful_requests += 1
    except ProviderFetchError:
        counts.failed += 1

    html = response.raw.decode("utf-8", errors="replace")
    parsed_rows = _merge_scoresgo_deltas(
        parse_livescores_html(html, base_url=response.resource_url), deltas
    )
    from football.providers.normalization.soccervital import _rows_to_fixtures

    today = response.fetched_at.astimezone(UTC).date()
    observations = _rows_to_fixtures(parsed_rows, response, match_date=today)
    counts.fetched = len(observations)
    resolved = sync._ingest_observations(observations, snapshot_id, counts, create_missing=False)
    sync.connection.commit()

    events_stored = 0
    if live_details_limit > 0 and resolved:
        resolved_map = {obs.provider_match_id: (obs, fid) for obs, fid in resolved}
        raw_map = {row.provider_match_id: row for row in parsed_rows}
        events_stored = _sync_match_events(
            sync, client, resolved_map, raw_map, limit=live_details_limit, counts=counts
        )
    summary = counts.to_dict()
    summary.update(
        {
            "provider": PROVIDER,
            "deltas_applied": len(deltas),
            "events_stored": events_stored,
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
            return normalize_livescores(resp)
        return normalize_schedule(resp)

    return recover_provider_results(
        sync,
        _fetch,
        _normalize,
        limit=limit,
        day=day,
        fixture_id=fixture_id,
        window=window,
        competition_root=competition_root,
    )
