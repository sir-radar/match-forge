"""Competition, fixture, history and standings persistence for the product sync."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID

from psycopg.errors import RaiseException

from football.product.api_football import (
    context_capability,
    fixture_status,
    inferred_division,
)
from football.product.competition_identity import normalize_canonical_competition
from football.product.derived_standings import calculate_standings
from football.product.domain import (
    fixture_identity,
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
    fixture_schedule_candidates,
    record_fixture_mapping_decision,
    regular_round,
)
from football.product.history_corrections import correct_stale_history
from football.product.identity_crosswalks import FOOTBALL_DATA_COMPETITIONS
from football.product.kickoff_time import OUTSIDE_REQUESTED_DAY, exact_provider_kickoff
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
)"""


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
            competition_id = self._competition_id(provider_id, snapshot_id)
            season = int(str(current["year"]))
            season_id = stable_id("season", competition_id, season)
            season_start, season_end = _season_date_bounds(
                current.get("start"), current.get("end"), provider_id, season, snapshot_id
            )
            country = str(country_data.get("name") or league.get("country") or "World")
            competition_type = str(league.get("type") or "Cup")
            name = str(league["name"])
            normalized_comp = normalize_canonical_competition(PROVIDER_CODE, name, country)
            with self.connection.cursor() as cursor:
                root_row = cursor.execute(
                    "SELECT football.product_competition_root(%s)", (competition_id,)
                ).fetchone()
                if root_row is not None and root_row[0] is not None:
                    competition_id = cast(UUID, root_row[0])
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
                            ELSE EXCLUDED.country END,
                        continent = CASE
                            WHEN football.product_competitions.metadata_status = 'VERIFIED'
                                AND lower(football.product_competitions.continent) <> 'unknown'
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

    def _store_fixtures(
        self,
        rows: Sequence[Mapping[str, Any]],
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        requested_day: date | None = None,
    ) -> list[Mapping[str, Any]]:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        stored: list[Mapping[str, Any]] = []
        fixture_ids: list[UUID] = []
        for row in rows:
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
                continue
            league = _mapping(row, "league")
            teams = _mapping(row, "teams")
            home = _mapping(teams, "home")
            away = _mapping(teams, "away")
            competition_id = self._competition_id(str(_integer(league, "id")), snapshot_id)
            season = int(league["season"])
            season_id = stable_id("season", competition_id, season)
            self._ensure_season(competition_id, season_id)
            if not self._competition_exists(competition_id):
                self._store_fixture_competition(row, competition_id, observed_at)
            country = str(league.get("country") or "World")
            home_id = self._team_id(home, country, snapshot_id, observed_at)
            away_id = self._team_id(away, country, snapshot_id, observed_at)
            match_id = self._product_fixture_id(
                PROVIDER_CODE,
                provider_fixture_id,
                snapshot_id,
                observed_at,
                (competition_id, season_id, home_id, away_id),
                season,
                kickoff,
                league.get("round"),
            )
            if match_id is None:
                continue
            status = fixture_status(provider_status)
            score_basis = _api_football_score_basis(provider_status)
            goals = _mapping(row, "goals")
            # An awarded result keeps the awarded score; form marks it as awarded.
            scored = status in {"FINISHED", "AWARDED"}
            home_score = goals.get("home") if scored else None
            away_score = goals.get("away") if scored else None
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
                        round_name = EXCLUDED.round_name, updated_at = EXCLUDED.updated_at,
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
                        _mapping(fixture, "venue").get("name"),
                        league.get("round"),
                        observed_at,
                        score_basis,
                    ),
                )
            stored.append(row)
            fixture_ids.append(match_id)
        # The caller commits the chunk; duplicates it created are resolved with it.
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
                        round_name = EXCLUDED.round_name, updated_at = EXCLUDED.updated_at,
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
    ) -> UUID | None:
        mapped = self._mapped_match_id(provider, native)
        competition, season_id, home, away = occurrence
        if mapped is not None:
            return self._validate_product_fixture_binding(
                provider, native, snapshot, observed, occurrence, mapped, kickoff, round_name
            )
        generated = fixture_identity(competition, str(season), kickoff, home, away)
        candidates = fixture_schedule_candidates(
            self.connection, occurrence, kickoff, round_name, native=(provider, native)
        )
        if not candidates or (len(candidates) == 1 and candidates[0][:2] == (generated, kickoff)):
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
    ) -> int:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        if rows:
            self._reset_standings(competition_id)
        count = 0
        for row in rows:
            team = _mapping(row, "team")
            team_id = self._fallback_team_id(team, snapshot_id, observed_at)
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
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO football.product_standings (
                        competition_id, team_id, position, played, won, drawn, lost,
                        goals_for, goals_against, goal_difference, points,
                        source_provider_code, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (competition_id, team_id) DO UPDATE SET
                        position = EXCLUDED.position, played = EXCLUDED.played,
                        won = EXCLUDED.won, drawn = EXCLUDED.drawn, lost = EXCLUDED.lost,
                        goals_for = EXCLUDED.goals_for, goals_against = EXCLUDED.goals_against,
                        goal_difference = EXCLUDED.goal_difference, points = EXCLUDED.points,
                        source_provider_code = EXCLUDED.source_provider_code,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (competition_id, team_id, *values, FALLBACK_PROVIDER_CODE, observed_at),
                )
                count += 1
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

    def _store_standings(
        self, rows: Sequence[Mapping[str, Any]], snapshot_id: UUID, observed_at: datetime
    ) -> int:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        count = 0
        for envelope in rows:
            league = _mapping(envelope, "league")
            competition_id = self._competition_id(str(_integer(league, "id")), snapshot_id)
            groups = cast(list[list[Mapping[str, Any]]], league.get("standings", []))
            if not groups:
                continue
            self._reset_standings(competition_id)
            for row in groups[0]:
                team = _mapping(row, "team")
                team_id = self._team_id(
                    team,
                    str(league.get("country") or ""),
                    snapshot_id,
                    observed_at,
                )
                all_results = _mapping(row, "all")
                goals = _mapping(all_results, "goals")
                with self.connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO football.product_standings (
                            competition_id, team_id, position, played, won, drawn, lost,
                            goals_for, goals_against, goal_difference, points,
                            source_provider_code, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (competition_id, team_id) DO UPDATE SET
                            position = EXCLUDED.position, played = EXCLUDED.played,
                            won = EXCLUDED.won, drawn = EXCLUDED.drawn, lost = EXCLUDED.lost,
                            goals_for = EXCLUDED.goals_for, goals_against = EXCLUDED.goals_against,
                            goal_difference = EXCLUDED.goal_difference, points = EXCLUDED.points,
                            source_provider_code = EXCLUDED.source_provider_code,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            competition_id,
                            team_id,
                            row["rank"],
                            all_results["played"],
                            all_results["win"],
                            all_results["draw"],
                            all_results["lose"],
                            goals["for"],
                            goals["against"],
                            row["goalsDiff"],
                            row["points"],
                            PROVIDER_CODE,
                            observed_at,
                        ),
                    )
                    count += 1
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

    def _reset_standings(self, competition_id: UUID) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM football.product_standings WHERE competition_id = %s",
                (competition_id,),
            )
