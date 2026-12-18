"""Competition, fixture, history and standings persistence for the product sync."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from psycopg.errors import RaiseException

from football.identity.names import fold
from football.product.api_football import (
    context_capability,
    fixture_status,
    inferred_division,
)
from football.product.competition_identity import normalize_canonical_competition
from football.product.derived_standings import calculate_standings
from football.product.domain import (
    fixture_identity,
    sha256_json,
    stable_id,
)
from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_deletion import deleted_fixture
from football.product.fixture_kickoff_authority import (
    OFFICIAL_SCHEDULE_CORRECTION,
    REJECTED_KICKOFF,
)
from football.product.fixture_same_event import resolve_new_fixtures
from football.product.fixture_schedule import (
    SCHEDULE_REVISION,
    conflicts_with_official_kickoff,
    fixture_schedule_candidates,
    record_fixture_mapping_decision,
    regular_round,
)
from football.product.history_corrections import correct_stale_history
from football.product.identity_crosswalks import FOOTBALL_DATA_COMPETITIONS
from football.product.kickoff_time import OUTSIDE_REQUESTED_DAY, exact_provider_kickoff
from football.product.standings_snapshots import (
    StandingRowInput,
    ValidatedStandingTable,
    allows_latest_standings_promotion,
    load_competition_team_index,
    lock_competition_for_standings,
    parse_provider_timestamp,
    validate_and_persist_standings_snapshot,
    validate_standing_table,
)
from football.product.sync_identity import ProductIdentityMixin
from football.product.sync_support import (
    FALLBACK_PROVIDER_CODE,
    PROVIDER_CODE,
    _api_football_score_basis,
    _football_data_fixture_season,
    _football_data_score_basis,
    _football_data_status,
    _integer,
    _mapping,
    _season_date_bounds,
)
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

_IDENTITY_CONFLICT = "unresolved canonical fixture identity conflict at team/timestamp"

# Fetch time orders listings for eligible updates. It cannot withdraw a final
# result or replace a known score basis with an unknown one.
_FIXTURE_RESULT_UPDATE_ALLOWED = """(
    football.product_fixtures.status <> 'FINISHED'
    OR (
        EXCLUDED.status = 'FINISHED'
        AND (
            football.product_fixtures.result_score_basis = 'UNKNOWN'
            OR EXCLUDED.result_score_basis <> 'UNKNOWN'
        )
    )
) AND NOT EXISTS (
    SELECT 1 FROM football.official_result_in_force(football.product_fixtures.fixture_id)
) AND NOT EXISTS (
    SELECT 1 FROM football.product_team_match_history h
    WHERE h.fixture_id = football.product_fixtures.fixture_id
      AND h.source_provider_code <> 'api_football'
      AND (h.home_goals, h.away_goals) IS DISTINCT FROM (EXCLUDED.home_score, EXCLUDED.away_score)
)"""


@dataclass(slots=True)
class MappingStats:
    observations_recorded: int = 0
    mapped_existing_fixtures: int = 0
    mapped_new_fixtures: int = 0
    unmapped_for_review: int = 0
    contradictory_for_review: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "observations_recorded": self.observations_recorded,
            "mapped_existing_fixtures": self.mapped_existing_fixtures,
            "mapped_new_fixtures": self.mapped_new_fixtures,
            "unmapped_for_review": self.unmapped_for_review,
            "contradictory_for_review": self.contradictory_for_review,
        }


class ProductStorageMixin(ProductIdentityMixin):
    """Persist competitions, fixtures, history and standings."""

    def _store_competitions(
        self, rows: Sequence[Mapping[str, Any]], snapshot_id: UUID, observed_at: datetime
    ) -> int:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        count = 0
        for row in rows:
            league = _mapping(row, "league")
            country_data = _mapping(row, "country")
            seasons = cast(list[Mapping[str, Any]], row.get("seasons", []))
            current = next((item for item in seasons if item.get("current") is True), None)
            if current is None:
                continue
            provider_id = str(_integer(league, "id"))
            country = str(country_data.get("name") or league.get("country") or "World")
            competition_type = str(league.get("type") or "Cup")
            name = str(league["name"])
            competition_id = self._competition_id(
                provider_id, snapshot_id, raw_name=name, raw_country=country
            )
            season = int(str(current["year"]))
            season_start, season_end = _season_date_bounds(
                current.get("start"), current.get("end"), provider_id, season, snapshot_id
            )
            normalized_comp = normalize_canonical_competition(PROVIDER_CODE, name, country)
            with self.connection.cursor() as cursor:
                has_root_fn = cursor.execute(
                    "SELECT to_regprocedure('football.product_competition_root(uuid)') IS NOT NULL"
                ).fetchone()
                if has_root_fn and has_root_fn[0]:
                    root_row = cursor.execute(
                        "SELECT football.product_competition_root(%s)", (competition_id,)
                    ).fetchone()
                    if root_row is not None and root_row[0] is not None:
                        competition_id = cast(UUID, root_row[0])
                season_id = stable_id("season", competition_id, season)
                cursor.execute(
                    "INSERT INTO football.competitions (id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (competition_id,),
                )
                cursor.execute(
                    """
                    INSERT INTO football.seasons (id, competition_id, start_date, end_date)
                    VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
                    """,
                    (season_id, competition_id, season_start, season_end),
                )
                cursor.execute(
                    """
                    INSERT INTO football.product_competitions (
                        competition_id, name, country, continent, division, competition_type,
                        season_label, fixtures_available, results_available, standings_available,
                        h2h_available, forecast_available, xg_available, team_stats_available,
                        availability_status, source_roles, updated_at, geographic_scope
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, true, true, %s,
                        false, false, false, false, 'NOT_ENOUGH_HISTORY', %s::jsonb, %s, %s
                    )
                    ON CONFLICT (competition_id) DO UPDATE SET
                        name = CASE WHEN football.product_competitions.metadata_status = 'VERIFIED'
                            THEN football.product_competitions.name
                            ELSE EXCLUDED.name END,
                        country = CASE
                            WHEN football.product_competitions.metadata_status = 'VERIFIED'
                                AND lower(football.product_competitions.country) <> 'unknown'
                            THEN football.product_competitions.country
                            WHEN lower(EXCLUDED.country) = 'unknown'
                                AND lower(COALESCE(football.product_competitions.country, 'unknown')) <> 'unknown'
                            THEN football.product_competitions.country
                            ELSE EXCLUDED.country END,
                        continent = CASE
                            WHEN football.product_competitions.metadata_status = 'VERIFIED'
                                AND lower(football.product_competitions.continent) <> 'unknown'
                            THEN football.product_competitions.continent
                            WHEN lower(EXCLUDED.continent) = 'unknown'
                                AND lower(COALESCE(football.product_competitions.continent, 'unknown')) <> 'unknown'
                            THEN football.product_competitions.continent
                            ELSE EXCLUDED.continent END,
                        geographic_scope = COALESCE(
                            football.product_competitions.geographic_scope,
                            EXCLUDED.geographic_scope),
                        division = EXCLUDED.division,
                        season_label = EXCLUDED.season_label,
                        standings_available = EXCLUDED.standings_available,
                        source_roles = EXCLUDED.source_roles, updated_at = EXCLUDED.updated_at
                    """,
                    (
                        competition_id,
                        normalized_comp.name,
                        normalized_comp.country,
                        normalized_comp.continent,
                        inferred_division(normalized_comp.name, competition_type),
                        competition_type.upper(),
                        str(season),
                        bool(current.get("coverage", {}).get("standings")),
                        json.dumps(
                            {
                                "fixtures": [PROVIDER_CODE],
                                "results": [PROVIDER_CODE],
                                "standings": [PROVIDER_CODE],
                                "h2h": [],
                                "team_stats": [],
                            }
                        ),
                        observed_at,
                        normalized_comp.geographic_scope,
                    ),
                )
                for resource in ("INJURIES", "SUSPENSIONS", "LINEUPS"):
                    cursor.execute(
                        """
                        INSERT INTO football.product_context_capabilities (
                            competition_id, provider, resource, status,
                            observed_at, source_snapshot_id
                        ) VALUES (%s, 'api_football', %s, %s, %s, %s)
                        ON CONFLICT (competition_id, provider, resource) DO UPDATE SET
                            status = CASE
                                WHEN football.product_context_capabilities.status =
                                     'PLAN_RESTRICTION'
                                 AND EXCLUDED.status <> 'UNSUPPORTED_BY_COMPETITION'
                                THEN football.product_context_capabilities.status
                                ELSE EXCLUDED.status
                            END,
                            observed_at = EXCLUDED.observed_at,
                            source_snapshot_id = EXCLUDED.source_snapshot_id
                        """,
                        (
                            competition_id,
                            resource,
                            context_capability(current, resource).value,
                            observed_at,
                            snapshot_id,
                        ),
                    )
            count += 1
        return count

    def _calculate_standings(self, competition_id: UUID, season: int, observed_at: datetime) -> int:
        """Fall back to completed results when provider standings are unavailable."""
        return calculate_standings(
            self.connection,
            competition_id,
            stable_id("season", competition_id, season),
            observed_at,
        )

    def _store_api_football_observation(
        self,
        row: Mapping[str, Any],
        snapshot_id: UUID,
        observed_at: datetime,
        canonical_fixture_id: UUID | None,
        *,
        kickoff: datetime,
        status: str,
        score_basis: str,
        home_score: int | None,
        away_score: int | None,
    ) -> bool:
        fixture = _mapping(row, "fixture")
        league = _mapping(row, "league")
        teams = _mapping(row, "teams")
        home = _mapping(teams, "home")
        away = _mapping(teams, "away")
        provider_fixture_id = str(_integer(fixture, "id"))
        provider_status = str(_mapping(fixture, "status").get("short") or "")
        elapsed = _mapping(fixture, "status").get("elapsed")
        match_minute = (
            elapsed
            if isinstance(elapsed, int) and not isinstance(elapsed, bool) and 0 <= elapsed <= 180
            else None
        )
        semantic_sha256 = sha256_json(
            {
                "provider": PROVIDER_CODE,
                "match_id": provider_fixture_id,
                "canonical_fixture_id": (
                    str(canonical_fixture_id) if canonical_fixture_id else None
                ),
                "status": status,
                "provider_status": provider_status or None,
                "scores": [home_score, away_score],
                "result_score_basis": score_basis,
                "clock": [match_minute, None, None],
                "source_updated_at": None,
                "kickoff_at": kickoff.astimezone(UTC).isoformat(),
            }
        )
        stale_after = observed_at + timedelta(minutes=15)
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.product_provider_fixture_observations (
                    semantic_sha256, provider_code, provider_match_id,
                    provider_competition_id, provider_competition_name,
                    provider_home_team_id, provider_home_team_name,
                    provider_away_team_id, provider_away_team_name,
                    canonical_fixture_id, source_snapshot_id,
                    kickoff_at, canonical_status, provider_status, home_score, away_score,
                    match_minute, added_time, period, source_updated_at, observed_at,
                    cache_expires_at, stale_after, last_fetched_at, result_score_basis
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                          %s, %s, %s, %s, %s, NULL, NULL, NULL, %s, NULL, %s, %s, %s)
                ON CONFLICT (semantic_sha256) DO UPDATE SET
                    canonical_fixture_id = COALESCE(
                        football.product_provider_fixture_observations.canonical_fixture_id,
                        EXCLUDED.canonical_fixture_id
                    ),
                    provider_competition_name = COALESCE(
                        football.product_provider_fixture_observations.provider_competition_name,
                        EXCLUDED.provider_competition_name
                    ),
                    provider_home_team_name = COALESCE(
                        football.product_provider_fixture_observations.provider_home_team_name,
                        EXCLUDED.provider_home_team_name
                    ),
                    provider_away_team_name = COALESCE(
                        football.product_provider_fixture_observations.provider_away_team_name,
                        EXCLUDED.provider_away_team_name
                    ),
                    last_fetched_at = GREATEST(
                        football.product_provider_fixture_observations.last_fetched_at,
                        EXCLUDED.last_fetched_at
                    )
                """,
                (
                    semantic_sha256,
                    PROVIDER_CODE,
                    provider_fixture_id,
                    str(_integer(league, "id")),
                    league.get("name"),
                    str(_integer(home, "id")),
                    home.get("name"),
                    str(_integer(away, "id")),
                    away.get("name"),
                    canonical_fixture_id,
                    snapshot_id,
                    kickoff,
                    status,
                    provider_status or None,
                    home_score,
                    away_score,
                    match_minute,
                    observed_at,
                    stale_after,
                    observed_at,
                    score_basis,
                ),
            )
            return bool(cursor.rowcount)

    def _record_unmapped_observation(
        self,
        row: Mapping[str, Any],
        snapshot_id: UUID,
        observed_at: datetime,
        stats: MappingStats,
        *,
        kickoff: datetime,
        status: str,
        score_basis: str,
        home_score: int | None,
        away_score: int | None,
        reason: str | None = None,
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        if reason is not None:
            provider_fixture_id = str(_integer(_mapping(row, "fixture"), "id"))
            record_fixture_mapping_decision(
                self.connection,
                PROVIDER_CODE,
                provider_fixture_id,
                observed_at,
                snapshot_id,
                None,
                "REVIEW_REQUIRED",
                reason,
                evidence or {},
            )
        if self._store_api_football_observation(
            row,
            snapshot_id,
            observed_at,
            None,
            kickoff=kickoff,
            status=status,
            score_basis=score_basis,
            home_score=home_score,
            away_score=away_score,
        ):
            stats.observations_recorded += 1
        stats.unmapped_for_review += 1

    def _resolve_fixture_entities(
        self,
        row: Mapping[str, Any],
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        persist_new_fixtures: bool,
        stats: MappingStats,
        obs_kwargs: Mapping[str, Any],
    ) -> tuple[UUID, UUID, UUID, UUID, int] | None:
        league = _mapping(row, "league")
        teams = _mapping(row, "teams")
        home, away = _mapping(teams, "home"), _mapping(teams, "away")
        provider_comp_id = str(_integer(league, "id"))
        competition_id = (
            self._competition_id(
                provider_comp_id,
                snapshot_id,
                raw_name=str(league.get("name") or "") or None,
                raw_country=str(league.get("country") or "") or None,
            )
            if persist_new_fixtures
            else self._existing_competition_id(provider_comp_id)
        )
        if competition_id is None:
            self._record_unmapped_observation(
                row,
                snapshot_id,
                observed_at,
                stats,
                reason="unmapped competition in mapping-only mode",
                evidence={"provider_competition_id": str(_integer(league, "id"))},
                **obs_kwargs,
            )
            return None
        season = int(league["season"])
        season_id = stable_id("season", competition_id, season)
        if persist_new_fixtures:
            self._ensure_season(competition_id, season_id)
            if not self._competition_exists(competition_id):
                self._store_fixture_competition(row, competition_id, observed_at)
        country = str(league.get("country") or "World")
        home_id = self._team_id(
            home, country, snapshot_id, observed_at, create_missing=persist_new_fixtures
        )
        away_id = self._team_id(
            away, country, snapshot_id, observed_at, create_missing=persist_new_fixtures
        )
        if home_id is None or away_id is None:
            self._record_unmapped_observation(
                row,
                snapshot_id,
                observed_at,
                stats,
                reason="unmapped team in mapping-only mode",
                evidence={
                    "provider_home_team_id": str(_integer(home, "id")),
                    "provider_away_team_id": str(_integer(away, "id")),
                },
                **obs_kwargs,
            )
            return None
        return competition_id, season_id, home_id, away_id, season

    def _store_one_fixture(
        self,
        row: Mapping[str, Any],
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        requested_day: date | None,
        persist_new_fixtures: bool,
        stats: MappingStats,
    ) -> UUID | None:
        fixture = _mapping(row, "fixture")
        provider_fixture_id = str(_integer(fixture, "id"))
        provider_status = str(_mapping(fixture, "status")["short"])
        kickoff = self._validated_kickoff(
            PROVIDER_CODE,
            provider_fixture_id,
            fixture.get("date"),
            snapshot_id,
            observed_at,
            requested_day,
            provider_status=provider_status,
            epoch=fixture.get("timestamp"),
        )
        if kickoff is None:
            return None
        status = fixture_status(provider_status)
        score_basis = _api_football_score_basis(provider_status)
        goals = _mapping(row, "goals")
        scored = status in {"FINISHED", "AWARDED"}
        home_score = goals.get("home") if scored else None
        away_score = goals.get("away") if scored else None
        obs_kwargs: dict[str, Any] = {
            "kickoff": kickoff,
            "status": status,
            "score_basis": score_basis,
            "home_score": home_score,
            "away_score": away_score,
        }
        entities = self._resolve_fixture_entities(
            row,
            snapshot_id,
            observed_at,
            persist_new_fixtures=persist_new_fixtures,
            stats=stats,
            obs_kwargs=obs_kwargs,
        )
        if entities is None:
            return None
        competition_id, season_id, home_id, away_id, season = entities
        league = _mapping(row, "league")
        match_id = self._product_fixture_id(
            PROVIDER_CODE,
            provider_fixture_id,
            snapshot_id,
            observed_at,
            (competition_id, season_id, home_id, away_id),
            season,
            kickoff,
            league.get("round"),
            persist_new_fixtures=persist_new_fixtures,
        )
        if match_id is None:
            self._record_unmapped_observation(row, snapshot_id, observed_at, stats, **obs_kwargs)
            return None
        with (
            fixture_attribution(self.connection, snapshot_id),
            self.connection.cursor() as cursor,
        ):
            if deleted_fixture(cursor, match_id):
                return None
            existed = (
                cursor.execute(
                    "SELECT 1 FROM football.product_fixtures WHERE fixture_id = %s",
                    (match_id,),
                ).fetchone()
                is not None
            )
            if not existed and not persist_new_fixtures:
                self._record_unmapped_observation(
                    row, snapshot_id, observed_at, stats, **obs_kwargs
                )
                return None
            if not existed:
                self._ensure_season(competition_id, season_id)
            cursor.execute(
                """
                INSERT INTO football.matches (id, competition_id, season_id)
                VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                """,
                (match_id, competition_id, season_id),
            )
            self._ensure_match_mapping(
                cursor, match_id, provider_fixture_id, snapshot_id, observed_at
            )
            cursor.execute(
                f"""
                INSERT INTO football.product_fixtures (
                    fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                    status, home_score, away_score, venue, round_name,
                    forecast_availability, updated_at, result_score_basis
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    'NOT_ENOUGH_HISTORY', %s, %s)
                ON CONFLICT (fixture_id) DO UPDATE SET
                    competition_id = EXCLUDED.competition_id,
                    home_team_id = EXCLUDED.home_team_id,
                    away_team_id = EXCLUDED.away_team_id,
                    kickoff_at = EXCLUDED.kickoff_at,
                    status = EXCLUDED.status, home_score = EXCLUDED.home_score,
                    away_score = EXCLUDED.away_score, venue = EXCLUDED.venue,
                    round_name = COALESCE(
                        NULLIF(EXCLUDED.round_name, ''),
                        football.product_fixtures.round_name
                    ),
                    updated_at = EXCLUDED.updated_at,
                    result_score_basis = EXCLUDED.result_score_basis
                WHERE football.product_fixtures.updated_at <= EXCLUDED.updated_at
                  AND {_FIXTURE_RESULT_UPDATE_ALLOWED}
                  AND (
                      football.product_fixtures.competition_id
                      IS DISTINCT FROM EXCLUDED.competition_id
                      OR football.product_fixtures.home_team_id
                      IS DISTINCT FROM EXCLUDED.home_team_id
                      OR football.product_fixtures.away_team_id
                      IS DISTINCT FROM EXCLUDED.away_team_id
                      OR football.product_fixtures.kickoff_at
                      IS DISTINCT FROM EXCLUDED.kickoff_at
                      OR football.product_fixtures.status IS DISTINCT FROM EXCLUDED.status
                      OR football.product_fixtures.home_score IS DISTINCT FROM EXCLUDED.home_score
                      OR football.product_fixtures.away_score IS DISTINCT FROM EXCLUDED.away_score
                      OR football.product_fixtures.venue IS DISTINCT FROM EXCLUDED.venue
                      OR (
                          NULLIF(EXCLUDED.round_name, '') IS NOT NULL
                          AND football.product_fixtures.round_name
                          IS DISTINCT FROM EXCLUDED.round_name
                      )
                      OR football.product_fixtures.result_score_basis
                      IS DISTINCT FROM EXCLUDED.result_score_basis
                  )
                """,
                (
                    match_id,
                    competition_id,
                    home_id,
                    away_id,
                    kickoff,
                    status,
                    home_score,
                    away_score,
                    _mapping(fixture, "venue").get("name"),
                    league.get("round"),
                    observed_at,
                    score_basis,
                ),
            )
            if self._store_api_football_observation(
                row, snapshot_id, observed_at, match_id, **obs_kwargs
            ):
                stats.observations_recorded += 1
            if existed:
                stats.mapped_existing_fixtures += 1
            else:
                stats.mapped_new_fixtures += 1
        return match_id

    def _store_fixtures(
        self,
        rows: Sequence[Mapping[str, Any]],
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        requested_day: date | None = None,
        persist_new_fixtures: bool = True,
        mapping_stats: MappingStats | None = None,
        resolve_duplicates: bool = True,
    ) -> list[Mapping[str, Any]]:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        stored: list[Mapping[str, Any]] = []
        fixture_ids: list[UUID] = []
        stats = mapping_stats if mapping_stats is not None else MappingStats()
        for row in rows:
            match_id = self._store_one_fixture(
                row,
                snapshot_id,
                observed_at,
                requested_day=requested_day,
                persist_new_fixtures=persist_new_fixtures,
                stats=stats,
            )
            if match_id is not None:
                stored.append(row)
                fixture_ids.append(match_id)
        # The caller commits the chunk; duplicates it created are resolved with it. A
        # score-only writer (score refresh) creates none and leaves identity alone.
        if resolve_duplicates:
            resolve_new_fixtures(self.connection, fixture_ids)
        return stored

    def _store_fallback_fixtures(
        self,
        rows: Sequence[Mapping[str, Any]],
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        requested_day: date | None = None,
    ) -> tuple[int, list[tuple[int, int]]]:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        reverse_codes = {code: league_id for league_id, code in FOOTBALL_DATA_COMPETITIONS.items()}
        count = 0
        league_seasons: set[tuple[int, int]] = set()
        fixture_ids: list[UUID] = []
        for row in rows:
            provider_fixture_id = str(_integer(row, "id"))
            kickoff = self._validated_kickoff(
                FALLBACK_PROVIDER_CODE,
                provider_fixture_id,
                row.get("utcDate"),
                snapshot_id,
                observed_at,
                requested_day,
            )
            if kickoff is None:
                continue
            competition = _mapping(row, "competition")
            league_id = reverse_codes.get(str(competition.get("code")))
            if league_id is None:
                continue
            competition_id = self._competition_id(str(league_id), snapshot_id)
            self._fallback_competition_mapping(
                str(competition["code"]), competition_id, snapshot_id, observed_at
            )
            if not self._competition_exists(competition_id):
                continue
            season = _football_data_fixture_season(row)
            season_id = stable_id("season", competition_id, season)
            self._ensure_season(competition_id, season_id)
            home = _mapping(row, "homeTeam")
            away = _mapping(row, "awayTeam")
            home_id = self._fallback_team_id(home, snapshot_id, observed_at)
            away_id = self._fallback_team_id(away, snapshot_id, observed_at)
            round_name = str(row.get("matchday") or row.get("stage") or "")
            match_id = self._product_fixture_id(
                FALLBACK_PROVIDER_CODE,
                provider_fixture_id,
                snapshot_id,
                observed_at,
                (competition_id, season_id, home_id, away_id),
                season,
                kickoff,
                round_name,
            )
            if match_id is None:
                continue
            status = _football_data_status(str(row.get("status")))
            score_basis = _football_data_score_basis(row)
            score = _mapping(_mapping(row, "score"), "fullTime")
            home_score = score.get("home") if status == "FINISHED" else None
            away_score = score.get("away") if status == "FINISHED" else None
            with (
                fixture_attribution(self.connection, snapshot_id),
                self.connection.cursor() as cursor,
            ):
                if deleted_fixture(cursor, match_id):
                    continue
                cursor.execute(
                    """
                    INSERT INTO football.matches (id, competition_id, season_id)
                    VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                    """,
                    (match_id, competition_id, season_id),
                )
                self._ensure_provider_match_mapping(
                    cursor,
                    match_id,
                    provider_fixture_id,
                    snapshot_id,
                    observed_at,
                    FALLBACK_PROVIDER_CODE,
                )
                cursor.execute(
                    f"""
                    INSERT INTO football.product_fixtures (
                        fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                        status, home_score, away_score, venue, round_name,
                        forecast_availability, updated_at, result_score_basis
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        'NOT_ENOUGH_HISTORY', %s, %s)
                    ON CONFLICT (fixture_id) DO UPDATE SET
                        kickoff_at = EXCLUDED.kickoff_at,
                        status = EXCLUDED.status, home_score = EXCLUDED.home_score,
                        away_score = EXCLUDED.away_score, venue = EXCLUDED.venue,
                        round_name = COALESCE(
                            NULLIF(EXCLUDED.round_name, ''),
                            football.product_fixtures.round_name
                        ),
                        updated_at = EXCLUDED.updated_at,
                        result_score_basis = EXCLUDED.result_score_basis
                    WHERE football.product_fixtures.updated_at <= EXCLUDED.updated_at
                      AND {_FIXTURE_RESULT_UPDATE_ALLOWED}
                    """,
                    (
                        match_id,
                        competition_id,
                        home_id,
                        away_id,
                        kickoff,
                        status,
                        home_score,
                        away_score,
                        row.get("venue"),
                        round_name,
                        observed_at,
                        score_basis,
                    ),
                )
                cursor.execute(
                    """
                    UPDATE football.product_competitions
                    SET fixtures_available = true,
                        source_roles = jsonb_set(source_roles, '{fixtures}',
                            '["football_data_org"]'::jsonb),
                        updated_at = %s
                    WHERE competition_id = %s
                    """,
                    (observed_at, competition_id),
                )
            count += 1
            league_seasons.add((league_id, season))
            fixture_ids.append(match_id)
        resolve_new_fixtures(self.connection, fixture_ids)
        return count, sorted(league_seasons)

    def _validated_kickoff(
        self,
        provider: str,
        native: str,
        value: object,
        snapshot: UUID,
        observed: datetime,
        requested_day: date | None,
        *,
        provider_status: str | None = None,
        epoch: object = None,
    ) -> datetime | None:
        try:
            if provider_status == "TBD":
                raise ValueError("provider kickoff is to be defined")
            kickoff = exact_provider_kickoff(value)
            if epoch is not None and (type(epoch) is not int or epoch != kickoff.timestamp()):
                raise ValueError("provider kickoff timestamp fields disagree")
            if requested_day is not None and kickoff.date() != requested_day:
                raise ValueError(OUTSIDE_REQUESTED_DAY)
        except ValueError as error:
            record_fixture_mapping_decision(
                self.connection,
                provider,
                native,
                observed,
                snapshot,
                None,
                "REVIEW_REQUIRED",
                str(error),
                {
                    "kickoff_at": value,
                    "provider_epoch": epoch,
                    "provider_status": provider_status,
                    "requested_date": str(requested_day) if requested_day else None,
                },
            )
            return None
        return kickoff

    def _product_fixture_id(
        self,
        provider: str,
        native: str,
        snapshot: UUID,
        observed: datetime,
        occurrence: tuple[UUID, UUID, UUID, UUID],
        season: int,
        kickoff: datetime,
        round_name: str | None,
        *,
        persist_new_fixtures: bool = True,
    ) -> UUID | None:
        mapped = self._mapped_match_id(provider, native)
        competition, season_id, home, away = occurrence
        if mapped is not None:
            if conflicts_with_official_kickoff(self.connection, mapped, kickoff):
                record_fixture_mapping_decision(
                    self.connection,
                    provider,
                    native,
                    observed,
                    snapshot,
                    mapped,
                    "REVIEW_REQUIRED",
                    "native kickoff change conflicts with the accepted official schedule",
                    {"candidate_kickoff_at": kickoff.isoformat()},
                )
                return None
            return self._validate_product_fixture_binding(
                provider, native, snapshot, observed, occurrence, mapped, kickoff, round_name
            )
        has_root_fn = self.connection.execute(
            "SELECT to_regprocedure('football.product_competition_root(uuid)') IS NOT NULL"
        ).fetchone()
        comp_filter = (
            "football.product_competition_root(f.competition_id)"
            " = football.product_competition_root(%s)"
            if (has_root_fn and has_root_fn[0])
            else "f.competition_id = %s"
        )
        exact_matches = self.connection.execute(
            f"""SELECT f.fixture_id
               FROM football.product_effective_fixtures f
               WHERE f.identity_status = 'VERIFIED'
                 AND {comp_filter}
                 AND football.product_team_merge_at(f.home_team_id, %s)
                     = football.product_team_merge_at(%s, %s)
                 AND football.product_team_merge_at(f.away_team_id, %s)
                     = football.product_team_merge_at(%s, %s)
                 AND f.kickoff_at = %s
                 AND NOT EXISTS (
                     SELECT 1 FROM football.match_provider_mappings mpm
                     JOIN football.providers p ON p.id = mpm.provider_id
                     WHERE mpm.match_id = f.fixture_id
                       AND p.code = %s
                       AND mpm.provider_match_id <> %s
                       AND mpm.valid_to IS NULL
                 )
               ORDER BY f.fixture_id""",
            (
                competition,
                observed,
                home,
                observed,
                observed,
                away,
                observed,
                kickoff,
                provider,
                native,
            ),
        ).fetchall()
        if len(exact_matches) == 1:
            matched_id = cast(UUID, exact_matches[0][0])
            record_fixture_mapping_decision(
                self.connection,
                provider,
                native,
                observed,
                snapshot,
                matched_id,
                "AUTO_ACCEPTED",
                "exact_occurrence_corroborated_v1",
                {
                    "competition_id": str(competition),
                    "home_team_id": str(home),
                    "away_team_id": str(away),
                    "kickoff_at": kickoff.isoformat(),
                },
            )
            return matched_id
        if len(exact_matches) > 1:
            record_fixture_mapping_decision(
                self.connection,
                provider,
                native,
                observed,
                snapshot,
                exact_matches[0][0],
                "REVIEW_REQUIRED",
                "multiple verified canonical fixtures match exact occurrence",
                {
                    "candidate_fixture_ids": [str(row[0]) for row in exact_matches],
                    "kickoff_at": kickoff.isoformat(),
                },
            )
            return None
        generated = fixture_identity(competition, str(season), kickoff, home, away)
        candidates = fixture_schedule_candidates(
            self.connection, occurrence, kickoff, round_name, native=(provider, native)
        )
        if not candidates:
            return generated if persist_new_fixtures else None
        if len(candidates) == 1 and candidates[0][:2] == (generated, kickoff):
            return generated
        if len(candidates) == 1 and candidates[0][1] == kickoff:
            candidate = candidates[0][0]
            if self._corroborates_schedule_revision(candidate, kickoff, round_name):
                return candidate
        record_fixture_mapping_decision(
            self.connection,
            provider,
            native,
            observed,
            snapshot,
            candidates[0][0],
            "REVIEW_REQUIRED",
            "nearby verified fixture requires occurrence evidence",
            {
                "candidate_fixture_ids": [str(candidate[0]) for candidate in candidates],
                "kickoff_at": kickoff.isoformat(),
                "round_name": round_name,
            },
        )
        return None

    def _validate_product_fixture_binding(
        self,
        provider: str,
        native: str,
        snapshot: UUID,
        observed: datetime,
        occurrence: tuple[UUID, UUID, UUID, UUID],
        mapped: UUID,
        kickoff: datetime,
        round_name: str | None,
    ) -> UUID | None:
        registered = self.connection.execute(
            """SELECT m.competition_id,m.season_id,f.home_team_id,f.away_team_id
               FROM football.matches m LEFT JOIN football.product_effective_fixtures f
                 ON f.fixture_id=m.id WHERE m.id=%s""",
            (mapped,),
        ).fetchone()
        if registered == occurrence or (
            registered is not None
            and registered[:2] == occurrence[:2]
            and registered[2:] == (None, None)
        ):
            return self._validate_bound_schedule(
                provider, native, snapshot, observed, mapped, kickoff, round_name
            )
        if (
            provider == FALLBACK_PROVIDER_CODE
            and registered is not None
            and registered[:2] != occurrence[:2]
        ):
            raise ValueError("football-data.org fixture season contradicts registered match")
        record_fixture_mapping_decision(
            self.connection,
            provider,
            native,
            observed,
            snapshot,
            None,
            "CONTRADICTORY",
            "native fixture binding contradicts competition, season or ordered teams",
            {"existing_fixture_id": str(mapped)},
        )
        return None

    def _validate_bound_schedule(
        self,
        provider: str,
        native: str,
        snapshot: UUID,
        observed: datetime,
        mapped: UUID,
        kickoff: datetime,
        round_name: str | None,
    ) -> UUID | None:
        lock = self.connection.execute(
            """SELECT f.kickoff_at,f.round_name,
                      f.status IN ('FINISHED','AWARDED') OR EXISTS (
                        SELECT 1 FROM football.product_provider_mapping_decisions d
                        WHERE d.candidate_fixture_id=f.fixture_id
                          AND ((d.disposition='AUTO_ACCEPTED' AND d.reason=%s)
                            OR (d.disposition='MANUAL_ACCEPTED' AND d.reason=%s))
                      ) OR EXISTS (
                        SELECT 1 FROM football.fixture_identity_resolutions r
                        WHERE r.canonical_real_fixture_id=f.fixture_id AND r.active
                          AND r.resolution_status='DUPLICATE_RESOLVED'
                          AND r.evidence_json ? 'schedule_move'
                      ) OR """
            + REJECTED_KICKOFF.format(fixture="f.fixture_id", kickoff="%s::timestamptz")
            + """
               FROM football.product_fixtures f
               WHERE f.fixture_id=%s AND f.kickoff_at<>%s""",
            (SCHEDULE_REVISION, OFFICIAL_SCHEDULE_CORRECTION, kickoff, mapped, kickoff),
        ).fetchone()
        incoming_round = regular_round(round_name)
        if lock is None or not (
            lock[2]
            or incoming_round is not None
            and regular_round(lock[1]) not in {None, incoming_round}
        ):
            return mapped
        record_fixture_mapping_decision(
            self.connection,
            provider,
            native,
            observed,
            snapshot,
            mapped,
            "REVIEW_REQUIRED",
            "native kickoff change conflicts with the accepted schedule, round or result",
            {
                "current_kickoff_at": lock[0].isoformat(),
                "kickoff_at": kickoff.isoformat(),
                "round_name": round_name,
            },
        )
        return None

    def _corroborates_schedule_revision(
        self, fixture: UUID, kickoff: datetime, round_name: str | None
    ) -> bool:
        round_number = regular_round(round_name)
        return (
            self.connection.execute(
                """SELECT 1 FROM football.product_provider_mapping_decisions
               WHERE candidate_fixture_id=%s AND disposition='AUTO_ACCEPTED' AND reason=%s
                 AND (evidence->>'kickoff_at')::timestamptz=%s
                 AND evidence->>'round_name'=%s LIMIT 1""",
                (fixture, SCHEDULE_REVISION, kickoff, round_number),
            ).fetchone()
            is not None
        )

    def _store_history(
        self, rows: Sequence[Mapping[str, Any]], snapshot_id: UUID, observed_at: datetime
    ) -> int:
        fixtures = self._store_fixtures(rows, snapshot_id, observed_at)
        return self._qualify_finished_history(fixtures, snapshot_id, observed_at)

    def _qualify_finished_history(
        self, fixtures: Sequence[Mapping[str, Any]], snapshot_id: UUID, observed_at: datetime
    ) -> int:
        """Offer stored regulation-time results to history qualification.

        Both the dated fixture request and the league-season history request end
        here, so a result enters history from whichever request saw it first. A
        later score from the same provider replaces the row; the append-only
        decisions keep the earlier value for earlier cutoffs.
        """
        count = conflicts = 0
        leagues: set[object] = set()
        with self.connection.cursor() as cursor:
            for row in fixtures:
                fixture = _mapping(row, "fixture")
                if _api_football_score_basis(str(_mapping(fixture, "status")["short"])) != (
                    "REGULATION_90"
                ):
                    continue
                provider_fixture_id = str(_integer(fixture, "id"))
                cursor.execute(
                    """
                    SELECT pf.fixture_id, pf.competition_id, pf.home_team_id, pf.away_team_id,
                           pf.kickoff_at, pf.home_score, pf.away_score,
                           h.source_provider_code = %s
                               AND (h.home_goals, h.away_goals)
                                   IS DISTINCT FROM (pf.home_score, pf.away_score)
                               OR h.fixture_id IS NULL AS needs_write,
                           h.source_provider_code <> %s
                               AND (h.home_goals, h.away_goals)
                                   IS DISTINCT FROM (pf.home_score, pf.away_score)
                               AS other_provider_stale
                    FROM football.product_fixtures pf
                    JOIN football.match_provider_mappings mpm ON mpm.match_id = pf.fixture_id
                    JOIN football.providers p ON p.id = mpm.provider_id
                    LEFT JOIN football.product_team_match_history h
                      ON h.fixture_id = pf.fixture_id
                    WHERE p.code = %s AND mpm.provider_match_id = %s
                      AND mpm.valid_to IS NULL
                      AND (mpm.valid_from IS NULL OR mpm.valid_from <= clock_timestamp())
                    """,
                    (PROVIDER_CODE, PROVIDER_CODE, PROVIDER_CODE, provider_fixture_id),
                )
                stored = cursor.fetchone()
                goals = _mapping(row, "goals")
                # The cited snapshot must itself show the stored score; a replayed
                # older response never re-qualifies a score corrected since.
                if (
                    stored is None
                    or stored[5] is None
                    or (goals.get("home"), goals.get("away")) != (stored[5], stored[6])
                ):
                    continue
                # The insert below would be a no-op: history already holds this
                # score, or holds another provider's row that this one never
                # replaces. Skipping it avoids a savepoint per row on replays.
                if not stored[7]:
                    # Another provider's row is replaced only when that provider has
                    # itself published this corrected final.
                    if stored[8] and correct_stale_history(self.connection, stored[0]):
                        count += 1
                        leagues.add(_mapping(row, "league").get("id"))
                    continue
                try:
                    with self.connection.transaction():
                        cursor.execute(
                            """
                            INSERT INTO football.product_team_match_history (
                                fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                                home_goals, away_goals, source_provider_code, source_snapshot_id
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (fixture_id) DO UPDATE SET
                                home_goals = EXCLUDED.home_goals, away_goals = EXCLUDED.away_goals,
                                source_snapshot_id = EXCLUDED.source_snapshot_id
                            WHERE football.product_team_match_history.source_provider_code
                                    = EXCLUDED.source_provider_code
                              AND (football.product_team_match_history.home_goals,
                                   football.product_team_match_history.away_goals)
                                  IS DISTINCT FROM (EXCLUDED.home_goals, EXCLUDED.away_goals)
                            """,
                            (*stored[:7], PROVIDER_CODE, snapshot_id),
                        )
                except RaiseException as error:
                    if str(error).partition("\n")[0] != _IDENTITY_CONFLICT:
                        raise
                    self._record_history_identity_conflict(row, stored, snapshot_id, observed_at)
                    conflicts += 1
                    continue
                if cursor.rowcount:
                    count += 1
                    leagues.add(_mapping(row, "league").get("id"))
        if leagues:
            self._mark_context_available(leagues, observed_at)
        self.history_identity_conflicts += conflicts
        return count

    def _record_history_identity_conflict(
        self,
        row: Mapping[str, Any],
        stored: Sequence[Any],
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> None:
        """Hand a same-team, same-kickoff collision to the existing identity review."""
        fixture_id, _competition, home_id, away_id, kickoff, home_goals, away_goals = stored[:7]
        existing = [
            item[0]
            for item in self.connection.execute(
                """SELECT fixture_id FROM football.product_team_match_history
                   WHERE fixture_id<>%s AND kickoff_at=%s
                     AND (home_team_id IN (%s,%s) OR away_team_id IN (%s,%s))
                   ORDER BY fixture_id""",
                (fixture_id, kickoff, home_id, away_id, home_id, away_id),
            ).fetchall()
        ]
        if not existing:
            return
        provider_match_id = str(_integer(_mapping(row, "fixture"), "id"))
        facts = {
            "fixture_id": str(fixture_id),
            "kickoff_at": kickoff.astimezone(UTC).isoformat(),
            "home_goals": home_goals,
            "away_goals": away_goals,
            "stage": "HISTORY_QUALIFICATION",
        }
        digest = hashlib.sha256(
            json.dumps(
                [
                    PROVIDER_CODE,
                    provider_match_id,
                    str(snapshot_id),
                    sorted(map(str, existing)),
                    facts,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        self.connection.execute(
            """INSERT INTO football.fixture_identity_ingestion_conflicts
               (conflict_sha256,provider_code,provider_match_id,source_snapshot_id,
                existing_fixture_ids,conflict_reason,incoming_facts,created_at)
               VALUES (%s,%s,%s,%s,%s,'TEAM_TIMESTAMP_CONFLICT',%s::jsonb,%s)
               ON CONFLICT (conflict_sha256) DO NOTHING""",
            (
                digest,
                PROVIDER_CODE,
                provider_match_id,
                snapshot_id,
                existing,
                json.dumps(facts, sort_keys=True),
                observed_at,
            ),
        )

    def _store_fallback_history(
        self,
        rows: Sequence[Mapping[str, Any]],
        competition_id: UUID,
        season: int,
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> int:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        season_id = stable_id("season", competition_id, season)
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.seasons (id, competition_id)
                VALUES (%s, %s) ON CONFLICT DO NOTHING
                """,
                (season_id, competition_id),
            )
        count = 0
        for row in rows:
            if (
                row.get("status") != "FINISHED"
                or _football_data_score_basis(row) != "REGULATION_90"
            ):
                continue
            home = _mapping(row, "homeTeam")
            away = _mapping(row, "awayTeam")
            score = _mapping(_mapping(row, "score"), "fullTime")
            home_goals = score.get("home")
            away_goals = score.get("away")
            if not isinstance(home_goals, int) or not isinstance(away_goals, int):
                continue
            provider_match_id = str(_integer(row, "id"))
            kickoff = self._validated_kickoff(
                FALLBACK_PROVIDER_CODE,
                provider_match_id,
                row.get("utcDate"),
                snapshot_id,
                observed_at,
                None,
            )
            if kickoff is None:
                continue
            home_id = self._fallback_team_id(home, snapshot_id, observed_at)
            away_id = self._fallback_team_id(away, snapshot_id, observed_at)
            match_id = self._product_fixture_id(
                FALLBACK_PROVIDER_CODE,
                provider_match_id,
                snapshot_id,
                observed_at,
                (competition_id, season_id, home_id, away_id),
                season,
                kickoff,
                str(row.get("matchday") or row.get("stage") or ""),
            )
            if match_id is None:
                continue
            with self.connection.cursor() as cursor:
                if deleted_fixture(cursor, match_id):
                    continue
                cursor.execute(
                    """
                    INSERT INTO football.matches (id, competition_id, season_id)
                    VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                    """,
                    (match_id, competition_id, season_id),
                )
                self._ensure_provider_match_mapping(
                    cursor,
                    match_id,
                    provider_match_id,
                    snapshot_id,
                    observed_at,
                    FALLBACK_PROVIDER_CODE,
                )
                cursor.execute(
                    """
                    INSERT INTO football.product_team_match_history (
                        fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                        home_goals, away_goals, source_provider_code, source_snapshot_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (fixture_id) DO NOTHING
                    """,
                    (
                        match_id,
                        competition_id,
                        home_id,
                        away_id,
                        kickoff,
                        home_goals,
                        away_goals,
                        FALLBACK_PROVIDER_CODE,
                        snapshot_id,
                    ),
                )
                count += cursor.rowcount
        if count:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE football.product_competitions
                    SET results_available = true, h2h_available = true,
                        team_stats_available = true,
                        source_roles = source_roles
                            || '{"results":["football_data_org"],
                                  "h2h":["football_data_org"],
                                  "team_stats":["matchforge_results"]}'::jsonb,
                        updated_at = %s
                    WHERE competition_id = %s
                    """,
                    (observed_at, competition_id),
                )
        return count

    def _store_fallback_standings(
        self,
        rows: Sequence[Mapping[str, Any]],
        competition_id: UUID,
        snapshot_id: UUID,
        observed_at: datetime,
        season_label: str = "",
    ) -> int:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        if not rows:
            return 0
        distinct_groups = {
            raw_group.strip().lower()
            for row in rows
            if isinstance((raw_group := row.get("_standing_group")), str) and raw_group.strip()
        }
        multi_group = len(distinct_groups) > 1
        team_index = load_competition_team_index(self.connection, competition_id)
        grouped: dict[tuple[str, str], list[StandingRowInput]] = {}
        for row in rows:
            values = (
                row.get("position"),
                row.get("playedGames"),
                row.get("won"),
                row.get("draw"),
                row.get("lost"),
                row.get("goalsFor"),
                row.get("goalsAgainst"),
                row.get("goalDifference"),
                row.get("points"),
            )
            if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
                continue
            stage, group_name = _normalize_standing_scope(
                row.get("_standing_stage"),
                row.get("_standing_group"),
                multi_group=multi_group,
            )
            if multi_group and not group_name:
                continue
            team = _mapping(row, "team")
            mapped_team_id = self._fallback_team_id(team, snapshot_id, observed_at)
            team_id = team_index.resolve(mapped_team_id, (team.get("name"), team.get("shortName")))
            if team_id is None:
                continue
            grouped.setdefault((stage, group_name), []).append(
                StandingRowInput(
                    team_id=team_id,
                    position=cast(int, values[0]),
                    played=cast(int, values[1]),
                    won=cast(int, values[2]),
                    drawn=cast(int, values[3]),
                    lost=cast(int, values[4]),
                    goals_for=cast(int, values[5]),
                    goals_against=cast(int, values[6]),
                    goal_difference=cast(int, values[7]),
                    points=cast(int, values[8]),
                )
            )
        validated = [
            table
            for (stage, group_name), table_rows in grouped.items()
            if (
                table := validate_standing_table(
                    stage, group_name, table_rows, season_label=season_label
                )
            )
            is not None
        ]
        if not validated:
            return 0
        count = self._persist_and_upsert_standings(
            competition_id,
            season_label,
            validated,
            FALLBACK_PROVIDER_CODE,
            snapshot_id,
            observed_at,
        )
        if count:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE football.product_competitions
                    SET standings_available = true,
                        source_roles = jsonb_set(source_roles, '{standings}',
                            '["football_data_org"]'::jsonb),
                        updated_at = %s
                    WHERE competition_id = %s
                    """,
                    (observed_at, competition_id),
                )
        return count

    def _persist_and_upsert_standings(
        self,
        competition_id: UUID,
        season_label: str,
        validated: Sequence[ValidatedStandingTable],
        provider_code: str,
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> int:
        allowed_tables: list[ValidatedStandingTable] = []
        for table in validated:
            _, check = validate_and_persist_standings_snapshot(
                self.connection,
                competition_id,
                season_label,
                table,
                provider_code,
                observed_at,
                source_snapshot_id=snapshot_id,
                source_kind="PROVIDER_OBSERVED",
            )
            if check.allowed:
                allowed_tables.append(table)
        if not allowed_tables:
            return 0
        return self._upsert_latest_standings(
            competition_id, season_label, allowed_tables, provider_code, observed_at
        )

    def _mark_context_available(self, league_ids: set[object], observed_at: datetime) -> None:
        for league_id in league_ids:
            if not isinstance(league_id, int):
                continue
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE football.product_competitions pc
                    SET h2h_available = true, team_stats_available = true,
                        source_roles = source_roles
                            || '{"h2h":["api_football"],
                                  "team_stats":["matchforge_results"]}'::jsonb,
                        updated_at = %s
                    FROM football.competition_provider_mappings cpm
                    JOIN football.providers p ON p.id = cpm.provider_id
                    WHERE pc.competition_id = cpm.competition_id
                      AND p.code = %s AND cpm.provider_competition_id = %s
                    """,
                    (observed_at, PROVIDER_CODE, str(league_id)),
                )

    def _parse_api_football_standings_rows(
        self,
        competition_id: UUID,
        country: str,
        groups: list[list[Mapping[str, Any]]],
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> dict[tuple[str, str], list[StandingRowInput]]:
        multi_group = len(groups) > 1
        team_index = load_competition_team_index(self.connection, competition_id)
        grouped: dict[tuple[str, str], list[StandingRowInput]] = {}
        for group_rows in groups:
            for row in group_rows:
                stage, group_name = _normalize_standing_scope(
                    None, row.get("group"), multi_group=multi_group
                )
                if multi_group and not group_name:
                    continue
                all_results = _mapping(row, "all")
                goals = _mapping(all_results, "goals")
                values = (
                    row.get("rank"),
                    all_results.get("played"),
                    all_results.get("win"),
                    all_results.get("draw"),
                    all_results.get("lose"),
                    goals.get("for"),
                    goals.get("against"),
                    row.get("goalsDiff"),
                    row.get("points"),
                )
                if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
                    continue
                team = _mapping(row, "team")
                mapped_team_id = self._team_id(team, country, snapshot_id, observed_at)
                team_id = team_index.resolve(mapped_team_id, (team.get("name"),))
                if team_id is None:
                    continue
                grouped.setdefault((stage, group_name), []).append(
                    StandingRowInput(
                        team_id=team_id,
                        position=cast(int, values[0]),
                        played=cast(int, values[1]),
                        won=cast(int, values[2]),
                        drawn=cast(int, values[3]),
                        lost=cast(int, values[4]),
                        goals_for=cast(int, values[5]),
                        goals_against=cast(int, values[6]),
                        goal_difference=cast(int, values[7]),
                        points=cast(int, values[8]),
                        provider_updated_at=parse_provider_timestamp(row.get("update")),
                    )
                )
        return grouped

    def _store_standings(
        self, rows: Sequence[Mapping[str, Any]], snapshot_id: UUID, observed_at: datetime
    ) -> int:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        count = 0
        for envelope in rows:
            league = _mapping(envelope, "league")
            competition_id = self._competition_id(str(_integer(league, "id")), snapshot_id)
            season_label = str(league.get("season") or "")
            groups = cast(list[list[Mapping[str, Any]]], league.get("standings", []))
            if not groups:
                continue
            grouped = self._parse_api_football_standings_rows(
                competition_id,
                str(league.get("country") or ""),
                groups,
                snapshot_id,
                observed_at,
            )
            validated = [
                table
                for (stage, group_name), table_rows in grouped.items()
                if (
                    table := validate_standing_table(
                        stage, group_name, table_rows, season_label=season_label
                    )
                )
                is not None
            ]
            if not validated:
                continue
            inserted = self._persist_and_upsert_standings(
                competition_id, season_label, validated, PROVIDER_CODE, snapshot_id, observed_at
            )
            if not inserted:
                continue
            count += inserted
            if inserted:
                with self.connection.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE football.product_competitions
                        SET standings_available = true, updated_at = %s
                        WHERE competition_id = %s
                        """,
                        (observed_at, competition_id),
                    )
        return count

    def _allows_latest_standings_replace(
        self,
        cursor: Any,
        competition_id: UUID,
        season_label: str,
        tables: Sequence[ValidatedStandingTable],
        observed_at: datetime,
    ) -> bool:
        new_ids = {row.team_id for table in tables for row in table.rows}
        new_played = {row.team_id: row.played for table in tables for row in table.rows}
        return allows_latest_standings_promotion(
            cursor,
            competition_id,
            new_team_ids=new_ids,
            target_season=season_label,
            newest_observed_at=observed_at,
            new_played_by_team=new_played,
        )

    def _upsert_latest_standings(
        self,
        competition_id: UUID,
        season_label: str,
        tables: Sequence[ValidatedStandingTable],
        provider_code: str,
        observed_at: datetime,
    ) -> int:
        count = 0
        seen_teams: set[UUID] = set()
        seen_positions: set[tuple[str, str, int]] = set()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            if not self._allows_latest_standings_replace(
                cursor, competition_id, season_label, tables, observed_at
            ):
                return 0
            cursor.execute(
                "DELETE FROM football.product_standings WHERE competition_id = %s",
                (competition_id,),
            )
            for table in tables:
                for row in table.rows:
                    pos_key = (table.stage, table.group_name, row.position)
                    if row.team_id in seen_teams or pos_key in seen_positions:
                        continue
                    seen_teams.add(row.team_id)
                    seen_positions.add(pos_key)
                    cursor.execute(
                        """
                        INSERT INTO football.product_standings (
                            competition_id, team_id, position, played, won, drawn, lost,
                            goals_for, goals_against, goal_difference, points,
                            source_provider_code, updated_at, stage, group_name, season_label
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (competition_id, team_id) DO UPDATE SET
                            position = EXCLUDED.position,
                            played = EXCLUDED.played,
                            won = EXCLUDED.won,
                            drawn = EXCLUDED.drawn,
                            lost = EXCLUDED.lost,
                            goals_for = EXCLUDED.goals_for,
                            goals_against = EXCLUDED.goals_against,
                            goal_difference = EXCLUDED.goal_difference,
                            points = EXCLUDED.points,
                            source_provider_code = EXCLUDED.source_provider_code,
                            updated_at = EXCLUDED.updated_at,
                            stage = EXCLUDED.stage,
                            group_name = EXCLUDED.group_name,
                            season_label = EXCLUDED.season_label
                        """,
                        (
                            competition_id,
                            row.team_id,
                            row.position,
                            row.played,
                            row.won,
                            row.drawn,
                            row.lost,
                            row.goals_for,
                            row.goals_against,
                            row.goal_difference,
                            row.points,
                            provider_code,
                            observed_at,
                            table.stage,
                            table.group_name,
                            season_label,
                        ),
                    )
                    count += 1
        return count

    def _reset_standings(self, competition_id: UUID) -> None:
        with self.connection.cursor() as cursor:
            lock_competition_for_standings(cursor, competition_id)
            cursor.execute(
                "DELETE FROM football.product_standings WHERE competition_id = %s",
                (competition_id,),
            )


_STANDING_SEPARATORS = re.compile(r"[\s_\-‐‑‒–—:]+")
_STANDING_GROUP_RE = re.compile(r"\b(?:group|grupo|groupe|gruppe|girone|grp) ([a-z0-9]+)\b")


def _normalize_standing_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return _STANDING_SEPARATORS.sub(" ", fold(value)).strip()


def _normalize_standing_scope(
    raw_stage: object,
    raw_group: object,
    *,
    multi_group: bool,
    multi_stage: bool = False,
) -> tuple[str, str]:
    stage_text = _normalize_standing_text(raw_stage)
    group_text = _normalize_standing_text(raw_group)

    if "league phase" in stage_text or "league stage" in stage_text:
        return "LEAGUE_PHASE", group_text
    if "league phase" in group_text or "league stage" in group_text:
        return "LEAGUE_PHASE", ""

    distinct_stage = (
        stage_text.upper()
        if multi_stage and stage_text and stage_text not in {"main", "regular season"}
        else ""
    )

    match = _STANDING_GROUP_RE.search(group_text)
    if match is not None and match.group(1) not in {"stage", "phase"}:
        return distinct_stage or "GROUP", f"group {match.group(1)}"

    if multi_group:
        if group_text:
            return distinct_stage or "GROUP", group_text
        return "", ""

    if distinct_stage:
        return distinct_stage, ""

    return "", ""
