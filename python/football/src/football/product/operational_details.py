"""Calendar and detail synchronisation for the operational provider sync."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from football.product.competition_geography import (
    refresh_competition_geography,
)
from football.product.external_prediction_recovery import discover_unmatched_external_fixtures
from football.product.external_predictions import settle_external_predictions
from football.product.fixture_reconciliation import (
    reconcile_product_fixtures,
    settle_fixture_identity,
)
from football.product.live_resources import (
    normalize_events,
    normalize_statistics,
)
from football.product.operational_observations import OperationalObservationMixin
from football.product.operational_support import (
    DetailCounts,
    FixtureObservation,
    SyncCounts,
    _cache_fresh_until,
    _detail_priority,
    _fotmob_resources,
    _newer_calendar_row,
)
from football.product.provider_admission import require_provider_permission
from football.product.result_supersession import supersede_provider_finals
from football.providers.base import ProviderFetchError
from football.providers.fotmob import (
    FotmobClient,
    FotmobLiveScore,
    FotmobResponse,
)
from football.providers.pitchapi import (
    PitchApiClient,
    PitchApiFixture,
    PitchApiResponse,
)

LOGGER = logging.getLogger(__name__)


class OperationalDetailMixin(OperationalObservationMixin):
    """Fetch calendars and prioritized match details for live sync runs."""

    def _fotmob_details(self, client: FotmobClient, row: FotmobLiveScore) -> DetailCounts:
        self.pacer.wait()
        try:
            response = client.match_details(row.provider_match_id)
        except (OSError, RuntimeError, ValueError):
            return DetailCounts(attempted_requests=1, failed_requests=1)
        snapshot = self._record_response(f"match-{row.provider_match_id}-details", response)
        fixture_id = self._resolve_fixture(row)
        resources = _fotmob_resources(response.data)
        if isinstance(response.data, Mapping) and "MATCH_DETAILS" in resources:
            from football.product.fotmob_details import extract_fotmob_enrichment

            enrichment = extract_fotmob_enrichment(response.data, match_status=row.status)
            if isinstance(resources["MATCH_DETAILS"], Mapping):
                resources["MATCH_DETAILS"] = {
                    **resources["MATCH_DETAILS"],
                    "match_info": enrichment["match_info"],
                    "contextual": enrichment["contextual"],
                    "completeness_profile": enrichment["completeness"],
                }
        eligibility = "INELIGIBLE_POST_MATCH" if row.status == "FINISHED" else "ELIGIBLE"
        stored = sum(
            self._store_family(
                row, fixture_id, resource_type, payload, response, snapshot, eligibility=eligibility
            )
            for resource_type, payload in resources.items()
        )
        self.connection.commit()
        failed = len(resources) - stored
        return DetailCounts(
            attempted_requests=1,
            successful_requests=1,
            failed_requests=failed,
            resources=stored,
            fresh_until=None if failed else _cache_fresh_until(response),
        )

    def _store_family(
        self,
        row: FixtureObservation,
        fixture_id: UUID | None,
        resource_type: str,
        payload: Mapping[str, Any] | list[Any],
        response: FotmobResponse | PitchApiResponse,
        snapshot: UUID,
        *,
        eligibility: str = "ELIGIBLE",
    ) -> bool:
        """Store one resource family in its own savepoint (V3 R09).

        A malformed family is skipped and reported; it never rolls back or blocks
        the other families of the fixture, or other fixtures in the run.
        """
        try:
            with self.connection.transaction():
                self._store_resource(
                    row.provider_match_id,
                    fixture_id,
                    resource_type,
                    payload,
                    response,
                    snapshot,
                    eligibility=eligibility,
                )
                self._store_normalized_resource(
                    row, resource_type, payload, response, snapshot, eligibility=eligibility
                )
        except (TypeError, ValueError, KeyError, AttributeError, psycopg.DataError) as error:
            LOGGER.warning(
                "resource family %s for %s %s was not stored: %s",
                resource_type,
                self.provider_code,
                row.provider_match_id,
                error,
            )
            return False
        return True

    def _pitchapi_details(self, client: PitchApiClient, row: PitchApiFixture) -> DetailCounts:
        fixture_id = self._resolve_fixture(row)
        self.connection.commit()
        attempted = 0
        successful = 0
        failed = 0
        resources = 0
        for endpoint, resource_type in (
            ("", "MATCH_DETAILS"),
            ("events", "EVENTS"),
            ("stats", "STATISTICS"),
            ("shots", "SHOTS"),
            ("momentum", "MOMENTUM"),
            ("lineups", "LINEUPS"),
            ("players", "PLAYER_RATINGS"),
            ("h2h", "H2H"),
        ):
            self.pacer.wait()
            attempted += 1
            try:
                response = (
                    client.match(row.provider_match_id)
                    if not endpoint
                    else client.match_resource(row.provider_match_id, endpoint)
                )
            except (OSError, RuntimeError, ValueError):
                failed += 1
                continue
            snapshot = self._record_response(
                f"match-{row.provider_match_id}-{endpoint or 'details'}", response
            )
            if self._store_family(
                row, fixture_id, resource_type, response.data, response, snapshot
            ):
                successful += 1
                resources += 1
            else:
                failed += 1
            self.connection.commit()
        return DetailCounts(attempted, successful, failed, resources)

    def _store_normalized_resource(
        self,
        row: FixtureObservation,
        resource_type: str,
        payload: Mapping[str, Any] | list[Any],
        response: FotmobResponse | PitchApiResponse,
        snapshot_id: UUID,
        *,
        eligibility: str = "ELIGIBLE",
    ) -> None:
        if resource_type == "EVENTS":
            normalized = normalize_events(
                self.provider_code,
                row.provider_match_id,
                payload,
                home_provider_team_id=row.provider_home_team_id,
                away_provider_team_id=row.provider_away_team_id,
            )
            normalized_type = "NORMALIZED_EVENTS"
        elif resource_type == "STATISTICS":
            normalized = normalize_statistics(self.provider_code, payload)
            normalized_type = "NORMALIZED_STATISTICS"
        else:
            return
        self._store_resource(
            row.provider_match_id,
            self._resolve_fixture(row),
            normalized_type,
            normalized,
            response,
            snapshot_id,
            eligibility=eligibility,
        )

    def _fetch_prioritized_details(
        self,
        resolved: Sequence[tuple[FixtureObservation, UUID | None]],
        detail: Any,
        *,
        bulk_limit: int,
        live_limit: int,
        recovery_ids: frozenset[str] = frozenset(),
        acquisition_counts: SyncCounts | None = None,
        recovery_counts: SyncCounts | None = None,
    ) -> tuple[DetailCounts, int, int]:
        attempted = successful = failed = resources = used_bulk = used_live = 0
        names = [f"match-{row.provider_match_id}-details" for row, _ in resolved]
        states = dict(
            self.connection.execute(
                """SELECT resource_name,last_attempt_at FROM football.product_provider_refresh_state
               WHERE provider_code = %s AND resource_name = ANY(%s)""",
                (self.provider_code, names),
            ).fetchall()
        )
        oldest = datetime.min.replace(tzinfo=UTC)
        for row, _fixture_id in sorted(
            resolved,
            key=lambda item: (
                not (
                    item[0].status in {"LIVE", "HALF_TIME", "INTERRUPTED", "SUSPENDED"}
                    and item[0].provider_match_id not in recovery_ids
                ),
                states.get(f"match-{item[0].provider_match_id}-details", oldest),
                _detail_priority(item[0], item[1]),
            ),
        ):
            is_live = (
                row.status in {"LIVE", "HALF_TIME", "INTERRUPTED", "SUSPENDED"}
                and row.provider_match_id not in recovery_ids
            )
            if is_live and used_live >= live_limit:
                continue
            if not is_live and used_bulk >= bulk_limit:
                continue
            name = f"match-{row.provider_match_id}-details"
            claimed = self._claim_refresh(name)
            if claimed is None:
                continue
            used_live += int(is_live)
            used_bulk += int(not is_live)
            try:
                item = cast(DetailCounts, detail(row))
            except (TypeError, ValueError, KeyError, AttributeError) as error:
                # A payload that cannot be split into families fails this fixture only.
                self.connection.rollback()
                LOGGER.warning(
                    "details for %s %s were not stored: %s",
                    self.provider_code,
                    row.provider_match_id,
                    error,
                )
                item = DetailCounts(attempted_requests=1, failed_requests=1)
            self._complete_refresh(name, claimed, item)
            scope = recovery_counts if row.provider_match_id in recovery_ids else acquisition_counts
            if scope is not None:
                self._add_detail_counts(scope, item)
            attempted += item.attempted_requests
            successful += item.successful_requests
            failed += item.failed_requests
            resources += item.resources
        return DetailCounts(attempted, successful, failed, resources), used_bulk, used_live

    @staticmethod
    def _add_detail_counts(counts: SyncCounts, item: DetailCounts) -> None:
        counts.attempted_requests += item.attempted_requests
        counts.successful_requests += item.successful_requests
        counts.failed += item.failed_requests
        counts.resources += item.resources

    @staticmethod
    def _record_missing_recovery(counts: SyncCounts, missing: set[str]) -> None:
        if missing:
            reason = "UNRESOLVED_FIXTURE_NOT_IN_PROVIDER_RESPONSE"
            counts.deferred_reasons[reason] = counts.deferred_reasons.get(reason, 0) + len(missing)

    def _recover_unresolved(
        self,
        from_date: date,
        fetch: Any,
        normalize: Any,
        limit: int,
        counts: SyncCounts,
        competition_id: str | None,
    ) -> list[tuple[FixtureObservation, UUID | None]]:
        targets = self.connection.execute(
            """SELECT (f.kickoff_at AT TIME ZONE 'UTC')::date,f.provider_match_id
               FROM football.product_recoverable_fixtures f
               LEFT JOIN football.product_provider_refresh_state state
                 ON state.provider_code=f.provider_code AND state.resource_name=
                     'fixtures-' || to_char(f.kickoff_at AT TIME ZONE 'UTC','YYYY-MM-DD')
               WHERE f.provider_code=%s
                 AND (%s::text IS NULL OR EXISTS (
                     SELECT 1 FROM football.competition_provider_mappings cm
                     JOIN football.providers p ON p.id=cm.provider_id AND p.code=f.provider_code
                     WHERE cm.competition_id=f.competition_id AND cm.provider_competition_id=%s
                       AND cm.valid_to IS NULL AND cm.mapping_confidence=1
                       AND football.product_mapping_trusted('competition',cm.id,cm.competition_id)))
                 AND f.kickoff_at < (%s::date::timestamp AT TIME ZONE 'UTC')
                 AND NOT EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                                 WHERE o.canonical_fixture_id=f.fixture_id
                                   AND o.provider_code=f.provider_code
                                   AND o.last_fetched_at>clock_timestamp()-%s)
                 AND (state.next_attempt_at IS NULL OR state.next_attempt_at<=clock_timestamp())
               ORDER BY state.last_attempt_at NULLS FIRST,f.kickoff_at,f.fixture_id
               LIMIT %s""",
            (
                self.provider_code,
                competition_id,
                competition_id,
                from_date,
                self.stale_after,
                limit,
            ),
        ).fetchall()
        days: dict[date, set[str]] = {}
        for day, match_id in targets:
            days.setdefault(day, set()).add(match_id)
        resolved: list[tuple[FixtureObservation, UUID | None]] = []
        for day, ids in days.items():
            name = f"fixtures-{day.isoformat()}"
            claimed = self._claim_refresh(name)
            if claimed is None:
                continue
            successful = 0
            counts.attempted_requests += 1
            try:
                self.pacer.wait()
                response = fetch(day)
                successful = 1
                counts.successful_requests += 1
                snapshot = self._record_response(name, response)
                self.connection.commit()
                rows = tuple(
                    row
                    for row in normalize(response)
                    if row.provider_match_id in ids
                    and (competition_id is None or row.provider_competition_id == competition_id)
                )
                rows = tuple(self._calendar_rows(rows, snapshot, day, counts))
                counts.fetched += len(rows)
                resolved.extend(
                    self._ingest_observations(rows, snapshot, counts, defer_identity_conflicts=True)
                )
                missing = ids - {row.provider_match_id for row in rows}
                self._record_missing_recovery(counts, missing)
            except (OSError, RuntimeError, ValueError) as error:
                counts.failed += 1
                reason = str(error).splitlines()[0]
                counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1
                self._complete_refresh(name, claimed, DetailCounts(1, successful, 1))
            else:
                self._complete_refresh(
                    name,
                    claimed,
                    DetailCounts(
                        1, 1, int(bool(missing)), fresh_until=_cache_fresh_until(response)
                    ),
                    error="RECOVERY_FIXTURES_MISSING" if missing else None,
                )
        with self.connection.transaction():
            reconcile_product_fixtures(self.connection)
        settle_fixture_identity(self.connection)
        return resolved

    def _sync_dates(
        self,
        from_date: date,
        through_date: date,
        *,
        fetch: Any,
        normalize: Any,
        detail: Any,
        details_limit: int,
        live_details_limit: int,
        competition_id: str | None,
        live_poll: Any = None,
    ) -> dict[str, object]:
        if through_date < from_date or (through_date - from_date).days > 366:
            raise ValueError("provider sync date range must be ordered and at most 367 days")
        if not 0 <= details_limit <= 100 or not 0 <= live_details_limit <= 100:
            raise ValueError("details limits must be between 0 and 100")
        sync_started = datetime.now(UTC)
        counts = SyncCounts()
        resolved_batch: dict[str, tuple[FixtureObservation, UUID | None]] = {}
        days_completeness: dict[str, dict[str, object]] = {}
        last_fetch_error: Exception | None = None
        day = through_date
        while day >= from_date:
            # Before each date window, so a decision taken during the run stops it here.
            require_provider_permission(self.connection, self.provider_code)
            self.connection.commit()
            self.progress(f"Fetching {self.provider_code} fixtures for {day.isoformat()}")
            self.pacer.wait()
            counts.attempted_requests += 1
            try:
                response = fetch(day)
            except ProviderFetchError as error:
                last_fetch_error = error
                counts.failed += 1
                _record_sync_date_state(
                    self.connection, self.provider_code, day, error=str(error)
                )
                days_completeness[day.isoformat()] = {
                    "status": "FAILED",
                    "fetched": 0,
                    "matched": 0,
                    "unmatched": 0,
                    "failed": 1,
                    "error": str(error)[:200],
                    "retry_recorded": True,
                }
                self.connection.commit()
                day -= timedelta(days=1)
                continue
            counts.successful_requests += 1
            snapshot_id = self._record_response(f"fixtures-{day.isoformat()}", response)
            self.connection.commit()
            rows: Sequence[FixtureObservation] = normalize(response)
            if competition_id is not None:
                rows = tuple(row for row in rows if row.provider_competition_id == competition_id)
            before_day = (counts.matched, counts.unmatched, counts.failed)
            rows = self._calendar_rows(rows, snapshot_id, day, counts)
            rows = tuple(row for row in rows if _newer_calendar_row(row, resolved_batch))
            counts.fetched += len(rows)
            self.progress(
                f"Matching {len(rows)} {self.provider_code} fixtures for {day.isoformat()}"
            )
            resolved = self._ingest_observations(
                rows, snapshot_id, counts, defer_identity_conflicts=True
            )
            resolved_batch.update(
                (row.provider_match_id, (row, fixture)) for row, fixture in resolved
            )
            days_completeness[day.isoformat()] = _day_completeness_entry(
                len(rows), before_day, counts
            )
            _record_sync_date_state(self.connection, self.provider_code, day, error=None)
            self.connection.commit()
            day -= timedelta(days=1)
        if counts.successful_requests == 0 and last_fetch_error is not None:
            raise last_fetch_error
        # Reconciliation is global, so one pass after every day is ingested
        # covers the whole range without re-taking the identity lock per day.
        self.progress("Reconciling duplicate fixtures")
        with self.connection.transaction():
            reconcile_product_fixtures(self.connection)
        settle_fixture_identity(self.connection)
        # Finals this provider superseded before the rule existed, or whose
        # blocking disagreement has since gone, are replaced on every sync.
        with self.connection.transaction():
            supersede_provider_finals(self.connection, self.provider_code)
        live_snapshots = None
        if live_poll is not None:
            self.progress("Polling live snapshots")
            live_snapshots = live_poll()
        self.progress("Fetching live match details")
        detail_counts, _, _ = self._fetch_prioritized_details(
            tuple(resolved_batch.values()),
            detail,
            bulk_limit=0,
            live_limit=live_details_limit,
        )
        self._add_detail_counts(counts, detail_counts)
        recovery_counts = SyncCounts()
        self.progress("Recovering unresolved fixtures")
        recovery = self._recover_unresolved(
            from_date, fetch, normalize, details_limit, recovery_counts, competition_id
        )
        bulk_batch = {
            key: value
            for key, value in resolved_batch.items()
            if value[0].status not in {"LIVE", "HALF_TIME", "INTERRUPTED", "SUSPENDED"}
        }
        recovery = [item for item in recovery if item[0].provider_match_id not in resolved_batch]
        bulk_batch.update((row.provider_match_id, (row, fixture)) for row, fixture in recovery)
        self.progress("Fetching match details")
        self._fetch_prioritized_details(
            tuple(bulk_batch.values()),
            detail,
            bulk_limit=details_limit,
            live_limit=0,
            recovery_ids=frozenset(row.provider_match_id for row, _ in recovery),
            acquisition_counts=counts,
            recovery_counts=recovery_counts,
        )
        self.progress("Discovering unmatched external prediction fixtures")
        external_discovery = discover_unmatched_external_fixtures(
            self.connection, self.data_root, limit=25
        )
        self.progress("Settling external predictions")
        settled = settle_external_predictions(self.connection, datetime.now(UTC))
        diagnostics = self._sync_diagnostics(sync_started, from_date)
        self.connection.commit()
        self.progress("Refreshing competition geography")
        geography = refresh_competition_geography(
            self.connection, self.data_root, self.provider_code
        )
        self.connection.commit()
        gap_dates = sorted(
            day_key for day_key, info in days_completeness.items() if info["status"] != "COMPLETE"
        )
        acquisition = {
            "status": _sync_run_status(counts, geography["invalid_snapshots"], gap_dates),
            **counts.to_dict(),
        }
        counts.add(recovery_counts)
        return {
            "current_acquisition": acquisition,
            "historical_recovery": {
                "status": "COMPLETED_WITH_ERRORS" if recovery_counts.failed else "COMPLETED",
                **recovery_counts.to_dict(),
            },
            "status": _sync_run_status(counts, geography["invalid_snapshots"], gap_dates),
            "provider": self.provider_code,
            "from_date": from_date.isoformat(),
            "through_date": through_date.isoformat(),
            "days": days_completeness,
            "recoverable_gap_dates": gap_dates,
            "external_discovery": external_discovery,
            "settled_external_predictions": settled,
            **({"live_snapshots": live_snapshots} if live_snapshots is not None else {}),
            "competition_geography": geography,
            **diagnostics,
            **counts.to_dict(),
        }


def _day_completeness_entry(
    acquired: int, before: tuple[int, int, int], counts: SyncCounts
) -> dict[str, object]:
    mapped = counts.matched - before[0]
    held = counts.unmatched - before[1]
    failed = counts.failed - before[2]
    enumeration_complete = failed == 0
    missing = held + failed
    return {
        "acquired": acquired,
        "mapped": mapped,
        "held": held,
        "failed": failed,
        "missing": missing,
        "enumeration_complete": enumeration_complete,
        "status": "COMPLETE" if enumeration_complete and missing == 0 else "COMPLETED_WITH_GAPS",
    }


MAX_SYNC_DATE_RETRIES = 8
SYNC_DATE_CLAIM_LEASE = timedelta(minutes=15)


def _record_sync_date_state(
    connection: psycopg.Connection[Any],
    provider_code: str,
    day: date,
    *,
    error: str | None,
) -> None:
    """Persist failed or succeeded sync-date state for durable retry discovery."""
    resource_name = f"sync-date:{day.isoformat()}"
    err_text = error[:300] if error is not None else None
    connection.execute(
        """INSERT INTO football.product_provider_refresh_state AS s (
               provider_code, resource_name, last_attempt_at, last_success_at,
               next_attempt_at, failed_requests, last_error
           ) VALUES (
               %(provider)s, %(resource)s, clock_timestamp(),
               CASE WHEN %(error)s::text IS NULL THEN clock_timestamp() ELSE NULL END,
               CASE WHEN %(error)s::text IS NULL THEN clock_timestamp()
                    ELSE clock_timestamp() + interval '15 minutes' END,
               CASE WHEN %(error)s::text IS NULL THEN 0 ELSE 1 END,
               %(error)s
           )
           ON CONFLICT (provider_code, resource_name) DO UPDATE SET
               last_attempt_at = excluded.last_attempt_at,
               last_success_at = COALESCE(excluded.last_success_at, s.last_success_at),
               failed_requests = CASE WHEN %(error)s::text IS NULL THEN 0
                                      ELSE s.failed_requests + 1 END,
               next_attempt_at = CASE
                   WHEN %(error)s::text IS NULL THEN clock_timestamp()
                   ELSE clock_timestamp() + least(
                       interval '24 hours',
                       interval '15 minutes' * power(2, least(s.failed_requests, 6))
                   )
               END,
               last_error = excluded.last_error""",
        {"provider": provider_code, "resource": resource_name, "error": err_text},
    )


def due_failed_sync_dates(
    connection: psycopg.Connection[Any],
    provider_code: str,
    *,
    limit: int = 7,
    max_attempts: int = MAX_SYNC_DATE_RETRIES,
) -> list[date]:
    """Return failed sync dates whose backoff window has elapsed and retries remain."""
    rows = connection.execute(
        """SELECT substring(resource_name from 11)
           FROM football.product_provider_refresh_state
           WHERE provider_code = %s
             AND resource_name LIKE 'sync-date:%%'
             AND failed_requests > 0
             AND failed_requests < %s
             AND (next_attempt_at IS NULL OR next_attempt_at <= clock_timestamp())
           ORDER BY next_attempt_at ASC NULLS FIRST, resource_name DESC
           LIMIT %s""",
        (provider_code, max_attempts, limit),
    ).fetchall()
    dates: list[date] = []
    for (raw,) in rows:
        try:
            dates.append(date.fromisoformat(str(raw)))
        except ValueError:
            continue
    return dates


def claim_due_failed_sync_dates(
    connection: psycopg.Connection[Any],
    provider_code: str,
    *,
    limit: int = 7,
    lease: timedelta = SYNC_DATE_CLAIM_LEASE,
    max_attempts: int = MAX_SYNC_DATE_RETRIES,
) -> list[date]:
    """Atomically claim due failed sync dates with a processing lease (SKIP LOCKED)."""
    rows = connection.execute(
        """WITH due AS (
               SELECT resource_name
               FROM football.product_provider_refresh_state
               WHERE provider_code = %s
                 AND resource_name LIKE 'sync-date:%%'
                 AND failed_requests > 0
                 AND failed_requests < %s
                 AND (next_attempt_at IS NULL OR next_attempt_at <= clock_timestamp())
               ORDER BY next_attempt_at ASC NULLS FIRST, resource_name DESC
               LIMIT %s
               FOR UPDATE SKIP LOCKED
           )
           UPDATE football.product_provider_refresh_state s
           SET last_attempt_at = clock_timestamp(),
               next_attempt_at = clock_timestamp() + %s
           FROM due
           WHERE s.provider_code = %s AND s.resource_name = due.resource_name
           RETURNING substring(s.resource_name from 11)""",
        (provider_code, max_attempts, limit, lease, provider_code),
    ).fetchall()
    connection.commit()
    dates: list[date] = []
    for (raw,) in rows:
        try:
            dates.append(date.fromisoformat(str(raw)))
        except ValueError:
            continue
    return dates


def exhausted_failed_sync_dates(
    connection: psycopg.Connection[Any],
    provider_code: str,
    *,
    max_attempts: int = MAX_SYNC_DATE_RETRIES,
) -> list[dict[str, Any]]:
    """Return failed sync dates that exhausted automatic retries for operator recovery."""
    rows = connection.execute(
        """SELECT substring(resource_name from 11), failed_requests,
                  last_attempt_at, last_error
           FROM football.product_provider_refresh_state
           WHERE provider_code = %s
             AND resource_name LIKE 'sync-date:%%'
             AND failed_requests >= %s
           ORDER BY last_attempt_at DESC NULLS LAST, resource_name DESC""",
        (provider_code, max_attempts),
    ).fetchall()
    return [
        {
            "date": str(r[0]),
            "failed_requests": int(r[1]),
            "last_attempt_at": r[2].isoformat() if r[2] else None,
            "last_error": r[3],
        }
        for r in rows
    ]


def _sync_run_status(counts: SyncCounts, invalid_snapshots: object, gap_dates: list[str]) -> str:
    if counts.failed or invalid_snapshots:
        return "COMPLETED_WITH_ERRORS"
    if gap_dates:
        return "COMPLETED_WITH_GAPS"
    return "COMPLETED"
