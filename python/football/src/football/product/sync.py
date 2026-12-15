"""Persist real MVP fixtures, context, standings, and pre-match forecasts."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, cast

from psycopg import Error as PsycopgError

from football.product.api_football import (
    ApiFootballError,
    CapabilityStatus,
    api_football_daily_limit,
    api_football_daily_reserve,
)
from football.product.api_football_planner import (
    AcquisitionPlan,
    BudgetState,
    DateCoverageState,
    DatePlanAction,
    plan_acquisition,
)
from football.product.context_ingestion import ContextObservationStore
from football.product.context_sync import (
    ContextResource,
    FixtureContextTarget,
    plan_context_requests,
)
from football.product.external_predictions import settle_external_predictions
from football.product.identity_admission import admit_provider_mappings
from football.product.provider_admission import require_provider_permission
from football.product.sync_forecasts import ProductForecastMixin
from football.product.sync_history import ProductHistoryMixin
from football.product.sync_storage import MappingStats
from football.product.sync_support import (
    FALLBACK_PROVIDER_CODE,
    HISTORY_JOB_LEASE,
    PRODUCT_FORECAST_ALGORITHM_VERSION,
    PROVIDER_CODE,
    HistoryWorkerFactory,
    _fixture_sync_dates,
    _history_sync_candidates,
    _league_seasons,
)
from football.storage.locks import lock_wait_stats

__all__ = [
    "FALLBACK_PROVIDER_CODE",
    "HISTORY_JOB_LEASE",
    "PRODUCT_FORECAST_ALGORITHM_VERSION",
    "PROVIDER_CODE",
    "HistoryWorkerFactory",
    "ProductSync",
]

# Fixtures written per identity-lock transaction on the dated fixture path.
FIXTURE_COMMIT_CHUNK = 25
logger = logging.getLogger(__name__)


def _history_summary(queue: dict[str, int]) -> dict[str, int]:
    return {
        key if key in {"history_matches", "standings_rows"} else f"history_queue_{key}": value
        for key, value in queue.items()
    }


class ProductSync(ProductHistoryMixin, ProductForecastMixin):
    def run(
        self,
        requested_date: date,
        *,
        fixture_from_date: date | None = None,
        history_concurrency: int = 3,
        refresh: bool = True,
        process_history: bool = True,
        persist_new_fixtures: bool = True,
        force_refresh: bool = False,
        plan_window_days: int | None = None,
        daily_reserve: int | None = None,
    ) -> dict[str, Any]:
        if history_concurrency <= 0:
            raise ValueError("history_concurrency must be positive")
        run_started = time.perf_counter()
        locks_before = lock_wait_stats()
        timings_ms: dict[str, float] = {}
        require_provider_permission(self.connection, PROVIDER_CODE)
        self.connection.commit()
        fixture_dates = _fixture_sync_dates(requested_date, fixture_from_date)
        fixture_history_start = fixture_from_date or fixture_dates[0]
        resolved_reserve = api_football_daily_reserve() if daily_reserve is None else daily_reserve
        budget_before = self._read_budget_state(daily_reserve=resolved_reserve)
        plan = self._build_acquisition_plan(
            fixture_dates,
            budget_before,
            plan_window_days=plan_window_days,
            force_refresh=force_refresh,
        )
        self.progress("Discovering competitions")
        stage_t0 = time.perf_counter()
        competition_count, remaining, discovery_error, competitions_cached = (
            self._sync_competitions(fetch_competitions=plan.fetch_competitions)
        )
        timings_ms["competitions_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        if remaining is None and budget_before.remaining_day is not None:
            remaining = budget_before.remaining_day
        stage_t0 = time.perf_counter()
        fixture_count, league_seasons, date_telemetry, mapping_stats = self._sync_fixtures(
            fixture_dates,
            plan=plan,
            persist_new_fixtures=persist_new_fixtures,
        )
        timings_ms["fixtures_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        self.progress("Fetching pre-match context")
        stage_t0 = time.perf_counter()
        context_observations = self.sync_context(remaining) if discovery_error is None else 0
        timings_ms["context_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        self._recover_abandoned_history_jobs()
        self.connection.commit()
        self._enqueue_history_jobs(league_seasons)
        self.connection.commit()
        queue_result = {}
        stage_t0 = time.perf_counter()
        if process_history:
            self.progress(f"Processing history queue ({len(league_seasons)} league seasons)")
            queue_result = _history_summary(self._process_history_queue(history_concurrency))
        timings_ms["history_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        self.progress("Admitting provider mappings")
        stage_t0 = time.perf_counter()
        for provider in (PROVIDER_CODE, FALLBACK_PROVIDER_CODE):
            admit_provider_mappings(self.connection, self.data_root, provider, commit_each=True)
        timings_ms["admission_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        completed_at = self._database_now()
        self.progress("Backfilling fixtures from history")
        stage_t0 = time.perf_counter()
        history_fixture_count = self.backfill_fixtures_from_history(
            fixture_history_start, requested_date, completed_at
        )
        timings_ms["backfill_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        self.progress("Settling external predictions")
        stage_t0 = time.perf_counter()
        try:
            settled_count = self._settle_external_predictions(completed_at)
            self.connection.commit()
        except PsycopgError as error:
            if error.sqlstate != "42501":
                raise
            logger.warning("Skipping automatic external prediction settlement (42501): %s", error)
            self.connection.rollback()
            settled_count = 0
        timings_ms["settlement_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        if refresh:
            self.progress("Refreshing forecasts")
        stage_t0 = time.perf_counter()
        forecast_count = (
            self.refresh_forecasts(completed_at, admit_mappings=False, commit_batches=True)
            if refresh
            else 0
        )
        self.connection.commit()
        timings_ms["forecasts_ms"] = round((time.perf_counter() - stage_t0) * 1000.0, 2)
        timings_ms["total_ms"] = round((time.perf_counter() - run_started) * 1000.0, 2)
        locks_after = lock_wait_stats()
        timings_ms["lock_wait_ms"] = round(
            float(locks_after["lock_wait_ms"]) - float(locks_before["lock_wait_ms"]), 2
        )
        timings_ms["lock_acquisitions"] = int(locks_after["lock_acquisitions"]) - int(
            locks_before["lock_acquisitions"]
        )
        budget_after = self._read_budget_state(daily_reserve=resolved_reserve)
        telemetry_snapshot = (
            self.client.telemetry_snapshot() if hasattr(self.client, "telemetry_snapshot") else {}
        )
        result: dict[str, Any] = {
            "competitions": competition_count,
            "competitions_cached": competitions_cached,
            "fixtures": fixture_count,
            "context_observations": context_observations,
            "fixtures_from_history": history_fixture_count,
            "forecasts": forecast_count,
            "settled_external_predictions": settled_count,
            **queue_result,
            "budget": {
                "daily_limit": api_football_daily_limit(),
                "daily_reserve": resolved_reserve,
                "requests_used_before": budget_before.requests_used,
                "requests_used_after": budget_after.requests_used,
                "requests_consumed": max(
                    0, budget_after.requests_used - budget_before.requests_used
                ),
                "remaining_day": budget_after.remaining_day,
                "remaining_minute": budget_after.remaining_minute,
                "exhausted": budget_after.exhausted,
                "planned_requests": plan.estimated_requests,
            },
            "date_range": {
                "from_date": fixture_dates[0].isoformat(),
                "to_date": fixture_dates[-1].isoformat(),
                "requested_days": len(fixture_dates),
                **date_telemetry,
            },
            "mapping_coverage": mapping_stats.to_dict(),
            "timings_ms": timings_ms,
            "telemetry": telemetry_snapshot,
        }
        if discovery_error is not None:
            result["competition_discovery_error"] = discovery_error
        return result

    def process_history(self, concurrency: int) -> dict[str, int]:
        """Work off the history queue that ``run(process_history=False)`` filled."""
        require_provider_permission(self.connection, PROVIDER_CODE)
        self.connection.commit()
        self.progress("Processing history queue")
        summary = _history_summary(self._process_history_queue(concurrency))
        self.progress("Admitting provider mappings")
        for provider in (PROVIDER_CODE, FALLBACK_PROVIDER_CODE):
            admit_provider_mappings(self.connection, self.data_root, provider, commit_each=True)
        return summary

    def _read_budget_state(self, *, daily_reserve: int = 0) -> BudgetState:
        try:
            row = self.connection.execute(
                """WITH clock AS (SELECT clock_timestamp() AS now)
                   SELECT COALESCE((SELECT b.requests_used
                                      FROM football.provider_request_budgets b
                                     WHERE b.provider_code = 'api_football'
                                       AND b.window_date = (now AT TIME ZONE 'UTC')::date), 0),
                          (SELECT b.remaining_requests
                             FROM football.provider_request_budgets b
                            WHERE b.provider_code = 'api_football'
                              AND b.window_date = (now AT TIME ZONE 'UTC')::date),
                          (SELECT CASE
                                      WHEN b.minute_window IS NOT NULL
                                       AND b.minute_window > now - interval '1 minute'
                                      THEN b.minute_remaining
                                      ELSE NULL
                                  END
                             FROM football.provider_request_budgets b
                            WHERE b.provider_code = 'api_football'
                              AND b.window_date = (now AT TIME ZONE 'UTC')::date),
                          COALESCE((SELECT b.exhausted
                                      FROM football.provider_request_budgets b
                                     WHERE b.provider_code = 'api_football'
                                       AND b.window_date = (now AT TIME ZONE 'UTC')::date), false),
                          (SELECT max(b.deferred_until)
                             FROM football.provider_request_budgets b
                            WHERE b.provider_code = 'api_football'
                              AND b.deferred_until > now)
                   FROM clock"""
            ).fetchone()
            self.connection.commit()
        except (PsycopgError, AttributeError):
            return BudgetState(0, None, None, False, None, daily_reserve=daily_reserve)
        if row is None:
            return BudgetState(0, None, None, False, None, daily_reserve=daily_reserve)
        return BudgetState(
            requests_used=int(row[0]),
            remaining_day=row[1],
            remaining_minute=row[2],
            exhausted=bool(row[3]),
            deferred_until=row[4],
            daily_reserve=daily_reserve,
        )

    def _build_acquisition_plan(
        self,
        fixture_dates: Sequence[date],
        budget: BudgetState,
        *,
        plan_window_days: int | None,
        force_refresh: bool,
    ) -> AcquisitionPlan:
        now = datetime.now(UTC)
        competitions_last_fetched_at: datetime | None = None
        coverage_by_date: dict[date, DateCoverageState] = {}
        try:
            comp_row = self.connection.execute(
                """SELECT max(s.acquired_at)
                     FROM football.source_snapshots s
                     JOIN football.providers p ON p.id = s.provider_id
                    WHERE p.code = %s
                      AND s.source_identity = 'competitions'
                      AND s.status = 'validated'""",
                (PROVIDER_CODE,),
            ).fetchone()
            if comp_row is not None:
                competitions_last_fetched_at = cast(datetime | None, comp_row[0])

            identities = [f"fixtures-{day.isoformat()}" for day in fixture_dates]
            snapshot_rows = self.connection.execute(
                """SELECT s.source_identity, max(s.acquired_at)
                     FROM football.source_snapshots s
                     JOIN football.providers p ON p.id = s.provider_id
                    WHERE p.code = %s
                      AND s.source_identity = ANY(%s)
                      AND s.status = 'validated'
                    GROUP BY s.source_identity""",
                (PROVIDER_CODE, identities),
            ).fetchall()
            snapshots_by_identity = {
                str(identity): cast(datetime, acquired_at)
                for identity, acquired_at in snapshot_rows
            }

            fixture_rows = self.connection.execute(
                """SELECT (f.kickoff_at AT TIME ZONE 'UTC')::date AS day,
                          count(*) AS total_fixtures,
                          count(*) FILTER (
                              WHERE NOT EXISTS (
                                  SELECT 1 FROM football.match_provider_mappings m
                                  JOIN football.providers p ON p.id = m.provider_id
                                  WHERE m.match_id = f.fixture_id
                                    AND p.code = %s
                                    AND m.valid_to IS NULL
                              )
                          ) AS unmapped_fixtures,
                          count(*) FILTER (
                              WHERE f.status IN (
                                  'SCHEDULED', 'LIVE', 'HALF_TIME', 'SUSPENDED', 'INTERRUPTED'
                              )
                          ) AS pending_or_live,
                          bool_and(
                              f.status IN ('FINISHED', 'CANCELLED', 'ABANDONED', 'AWARDED')
                          ) AS all_terminal,
                          max(f.kickoff_at) AS latest_kickoff_at
                     FROM football.product_fixtures f
                    WHERE (f.kickoff_at AT TIME ZONE 'UTC')::date = ANY(%s)
                    GROUP BY 1""",
                (PROVIDER_CODE, list(fixture_dates)),
            ).fetchall()
            for day_val, total, unmapped, pending_live, all_term, latest_ko in fixture_rows:
                coverage_by_date[cast(date, day_val)] = DateCoverageState(
                    day=cast(date, day_val),
                    last_snapshot_at=snapshots_by_identity.get(
                        f"fixtures-{cast(date, day_val).isoformat()}"
                    ),
                    total_canonical_fixtures=int(total),
                    unmapped_canonical_fixtures=int(unmapped),
                    pending_or_live_fixtures=int(pending_live),
                    all_fixtures_terminal=bool(all_term),
                    latest_kickoff_at=cast(datetime | None, latest_ko),
                )
            for day in fixture_dates:
                if day not in coverage_by_date:
                    coverage_by_date[day] = DateCoverageState(
                        day=day,
                        last_snapshot_at=snapshots_by_identity.get(f"fixtures-{day.isoformat()}"),
                    )
            self.connection.commit()
        except (PsycopgError, AttributeError):
            pass
        return plan_acquisition(
            fixture_dates,
            now=now,
            budget=budget,
            coverage_by_date=coverage_by_date,
            competitions_last_fetched_at=competitions_last_fetched_at,
            plan_window_days=plan_window_days,
            force_refresh=force_refresh,
        )

    def _sync_competitions(
        self, *, fetch_competitions: bool = True
    ) -> tuple[int, int | None, str | None, bool]:
        if not fetch_competitions:
            return 0, None, None, True
        try:
            response = self.client.competitions()
        except ApiFootballError as error:
            if self.history_fallback is None:
                raise
            return 0, None, str(error), False
        snapshot = self._record_response("competitions", response)
        count = self._store_competitions(response.rows, snapshot, response.fetched_at)
        self.connection.commit()
        return count, response.remaining_day, None, False

    def sync_context(self, remaining_day: int | None, now: datetime | None = None) -> int:
        """Fetch enabled pre-match context without letting provider failures break fixture sync."""
        now = now or datetime.now(UTC)
        if not self.context_config.context_enabled:
            return 0
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT fixture.fixture_id, mapping.provider_match_id, fixture.kickoff_at,
                       injury.status, lineup.status,
                       (SELECT max(snapshot.acquired_at)
                          FROM football.source_snapshots snapshot
                         WHERE snapshot.provider_id = provider.id
                           AND snapshot.source_identity =
                               'fixture-' || mapping.provider_match_id || '-injuries'),
                       (SELECT max(snapshot.acquired_at)
                          FROM football.source_snapshots snapshot
                         WHERE snapshot.provider_id = provider.id
                           AND snapshot.source_identity =
                               'fixture-' || mapping.provider_match_id || '-lineups'),
                       (SELECT count(DISTINCT team_id) = 2
                          FROM football.product_lineup_observations observation
                         WHERE observation.fixture_id = fixture.fixture_id
                           AND observation.lineup_mode = 'CONFIRMED'),
                       fixture.home_team_id, fixture.away_team_id
                FROM football.product_fixtures fixture
                JOIN football.match_provider_mappings mapping
                  ON mapping.match_id = fixture.fixture_id
                JOIN football.providers provider ON provider.id = mapping.provider_id
                JOIN football.product_context_capabilities injury
                  ON injury.competition_id = fixture.competition_id
                 AND injury.provider = 'api_football' AND injury.resource = 'INJURIES'
                JOIN football.product_context_capabilities lineup
                  ON lineup.competition_id = fixture.competition_id
                 AND lineup.provider = 'api_football' AND lineup.resource = 'LINEUPS'
                WHERE provider.code = 'api_football' AND fixture.status = 'SCHEDULED'
                  AND fixture.kickoff_at > %s
                  AND fixture.kickoff_at <= %s + interval '72 hours'
                ORDER BY fixture.kickoff_at, fixture.fixture_id
                """,
                (now, now),
            )
            rows = cursor.fetchall()
        targets = tuple(
            FixtureContextTarget(str(row[1]), row[2], row[3], row[4], row[5], row[6], row[7])
            for row in rows
        )
        by_provider_id = {str(row[1]): (row[0], row[2]) for row in rows}
        requests = plan_context_requests(targets, now, remaining_day, self.context_config)
        store = ContextObservationStore(self.connection)
        count = 0
        for request in requests:
            self.connection.commit()
            fixture_id, kickoff_at = by_provider_id[request.provider_fixture_id]
            try:
                if request.resource is ContextResource.INJURIES:
                    response = self.client.injuries(int(request.provider_fixture_id))
                    snapshot_id = self._record_response(
                        f"fixture-{request.provider_fixture_id}-injuries", response
                    )
                    count += store.persist_availability(fixture_id, response, snapshot_id)
                else:
                    response = self.client.lineups(int(request.provider_fixture_id))
                    snapshot_id = self._record_response(
                        f"fixture-{request.provider_fixture_id}-lineups", response
                    )
                    count += store.persist_lineups(fixture_id, kickoff_at, response, snapshot_id)
            except ApiFootballError as error:
                if error.capability_status is not None:
                    affected_resources = (
                        ("INJURIES", "SUSPENSIONS")
                        if request.resource is ContextResource.INJURIES
                        else (request.resource.value,)
                    )
                    for resource in affected_resources:
                        with self.connection.cursor() as cursor:
                            cursor.execute(
                                """
                                UPDATE football.product_context_capabilities capability
                                SET status = %s, observed_at = %s
                                FROM football.product_fixtures fixture
                                WHERE fixture.fixture_id = %s
                                  AND capability.competition_id = fixture.competition_id
                                  AND capability.provider = 'api_football'
                                  AND capability.resource = %s
                                """,
                                (
                                    error.capability_status.value,
                                    now,
                                    fixture_id,
                                    resource,
                                ),
                            )
                continue
            except ValueError as error:
                self.connection.rollback()
                logger.warning(
                    "Skipping invalid context payload for fixture %s "
                    "(provider_fixture_id=%s, resource=%s): %s",
                    fixture_id,
                    request.provider_fixture_id,
                    request.resource.value,
                    error,
                )
                continue
        fixtures = tuple((row[0], row[2], row[8], row[9]) for row in rows)
        count += store.persist_predicted_lineups(fixtures, now)
        store.persist_context_snapshots(fixtures, now)
        return count

    def _sync_fixtures(
        self,
        fixture_dates: Sequence[date],
        *,
        plan: AcquisitionPlan | None = None,
        persist_new_fixtures: bool = True,
    ) -> tuple[int, list[tuple[int, int]], dict[str, object], MappingStats]:
        fixture_count = 0
        league_seasons: set[tuple[int, int]] = set()
        mapping_stats = MappingStats()
        fetched_dates: list[str] = []
        cached_dates: list[str] = []
        skipped_plan_window_dates: list[str] = list(
            d.isoformat() for d in (plan.skipped_plan_window_dates if plan else ())
        )
        skipped_budget_dates: list[str] = list(
            d.isoformat() for d in (plan.skipped_budget_dates if plan else ())
        )
        if plan is None:
            actions = [(day, DatePlanAction.FETCH) for day in fixture_dates]
        else:
            actions = [
                (item.day, item.action)
                for item in plan.date_actions
                if item.action in {DatePlanAction.FETCH, DatePlanAction.REUSE_CACHE}
            ]

        budget_exhausted = False
        for fixture_date, action in actions:
            if action is DatePlanAction.REUSE_CACHE:
                self.progress(f"Replaying cached fixtures for {fixture_date.isoformat()}")
                self.connection.commit()
                stored_count, stored_leagues = self._replay_retained_date_snapshot(
                    fixture_date,
                    persist_new_fixtures=persist_new_fixtures,
                    mapping_stats=mapping_stats,
                )
                fixture_count += stored_count
                league_seasons.update(stored_leagues)
                cached_dates.append(fixture_date.isoformat())
                self.connection.commit()
                continue

            if budget_exhausted:
                skipped_budget_dates.append(fixture_date.isoformat())
                continue

            self.progress(f"Fetching fixtures for {fixture_date.isoformat()}")
            self.connection.commit()
            try:
                stored_count, stored_leagues = self._store_requested_fixtures(
                    fixture_date,
                    persist_new_fixtures=persist_new_fixtures,
                    mapping_stats=mapping_stats,
                )
                fixture_count += stored_count
                league_seasons.update(stored_leagues)
                fetched_dates.append(fixture_date.isoformat())
            except ApiFootballError as error:
                if error.capability_status is CapabilityStatus.PLAN_RESTRICTION:
                    skipped_plan_window_dates.append(fixture_date.isoformat())
                elif error.retry_after is not None:
                    skipped_budget_dates.append(fixture_date.isoformat())
                    budget_exhausted = True
                else:
                    raise
            self.connection.commit()

        league_seasons.update(self._scheduled_history_leagues())
        ordered_leagues = _history_sync_candidates(
            league_seasons,
            self._history_sync_attempts(league_seasons),
        )
        telemetry: dict[str, object] = {
            "fetched_dates": fetched_dates,
            "cached_dates": cached_dates,
            "skipped_plan_window_dates": skipped_plan_window_dates,
            "skipped_budget_dates": skipped_budget_dates,
        }
        return fixture_count, ordered_leagues, telemetry, mapping_stats

    def _replay_retained_date_snapshot(
        self,
        requested_date: date,
        *,
        persist_new_fixtures: bool = True,
        mapping_stats: MappingStats | None = None,
    ) -> tuple[int, list[tuple[int, int]]]:
        try:
            row = self.connection.execute(
                """SELECT s.id, s.acquired_at, s.manifest_path, s.manifest_sha256
                     FROM football.source_snapshots s
                     JOIN football.providers p ON p.id = s.provider_id
                    WHERE p.code = %s
                      AND s.source_identity = %s
                      AND s.status = 'validated'
                    ORDER BY s.acquired_at DESC, s.id DESC
                    LIMIT 1""",
                (PROVIDER_CODE, f"fixtures-{requested_date.isoformat()}"),
            ).fetchone()
        except (PsycopgError, AttributeError):
            return 0, []
        if row is None:
            return 0, []
        from football.product.history_requalification import _rows as retained_fixture_rows

        snapshot_id, acquired_at, path, sha256 = row
        try:
            rows = retained_fixture_rows(self.data_root, path, sha256)
        except (OSError, ValueError):
            return 0, []
        try:
            already_applied = (
                self.connection.execute(
                    """SELECT 1 FROM football.product_provider_fixture_observations
                       WHERE source_snapshot_id = %s LIMIT 1""",
                    (snapshot_id,),
                ).fetchone()
                is not None
            )
        except (PsycopgError, AttributeError):
            already_applied = False
        if already_applied:
            return len(rows), _league_seasons(rows)
        fixtures: list[Mapping[str, Any]] = []
        for start in range(0, len(rows), FIXTURE_COMMIT_CHUNK):
            chunk = rows[start : start + FIXTURE_COMMIT_CHUNK]
            stored = self._store_fixtures(
                chunk,
                snapshot_id,
                acquired_at,
                requested_day=requested_date,
                persist_new_fixtures=persist_new_fixtures,
                mapping_stats=mapping_stats,
            )
            self._qualify_finished_history(stored, snapshot_id, acquired_at)
            self.connection.commit()
            fixtures.extend(stored)
        return len(fixtures), _league_seasons(fixtures)

    def _store_requested_fixtures(
        self,
        requested_date: date,
        *,
        persist_new_fixtures: bool = True,
        mapping_stats: MappingStats | None = None,
    ) -> tuple[int, list[tuple[int, int]]]:
        try:
            response = self.client.fixtures_for_date(requested_date, paginate=True)
        except ApiFootballError as error:
            if (
                error.capability_status is CapabilityStatus.PLAN_RESTRICTION
                or error.retry_after is not None
            ):
                fallback = self._fallback_fixtures(requested_date)
                if fallback is not None:
                    snapshot = self._record_fallback_response(
                        f"fixtures-{requested_date}", fallback
                    )
                    return self._store_fallback_fixtures(
                        fallback.rows, snapshot, fallback.fetched_at, requested_day=requested_date
                    )
                raise
            response = None
        except RuntimeError:
            response = None
        if response is not None and response.rows:
            snapshot = self._record_response(f"fixtures-{requested_date}", response)
            self.connection.commit()
            fixtures: list[Mapping[str, Any]] = []
            # A full day can hold well over a thousand fixtures. Committing each
            # chunk releases the identity admission lock between chunks so the
            # live provider syncs and result recovery are not starved meanwhile.
            for start in range(0, len(response.rows), FIXTURE_COMMIT_CHUNK):
                chunk = response.rows[start : start + FIXTURE_COMMIT_CHUNK]
                stored = self._store_fixtures(
                    chunk,
                    snapshot,
                    response.fetched_at,
                    requested_day=requested_date,
                    persist_new_fixtures=persist_new_fixtures,
                    mapping_stats=mapping_stats,
                )
                self._qualify_finished_history(stored, snapshot, response.fetched_at)
                self.connection.commit()
                fixtures.extend(stored)
            return len(fixtures), _league_seasons(fixtures)
        fallback = self._fallback_fixtures(requested_date)
        if fallback is not None:
            snapshot = self._record_fallback_response(f"fixtures-{requested_date}", fallback)
            return self._store_fallback_fixtures(
                fallback.rows, snapshot, fallback.fetched_at, requested_day=requested_date
            )
        if response is not None:
            self._record_response(f"fixtures-{requested_date}", response)
            return 0, []
        raise ValueError("fixture providers unavailable")

    def _settle_external_predictions(self, settled_at: datetime) -> int:
        return settle_external_predictions(self.connection, settled_at)
