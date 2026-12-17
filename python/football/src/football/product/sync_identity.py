"""Provider identifier resolution for the product sync."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from football.identity.decisions import Decision, Outcome
from football.identity.names import normalize_team_name
from football.identity.resolver import IdentityResolver
from football.product.api_football import inferred_division
from football.product.competition_geography import db_geographic_scope
from football.product.competition_identity import (
    competition_name_key,
    country_slug,
    normalize_canonical_competition,
)
from football.product.competition_identity_aliases import CompetitionAliases
from football.product.domain import stable_id
from football.product.sync_support import (
    FALLBACK_PROVIDER_CODE,
    PROVIDER_CODE,
    ProductSyncBase,
    _integer,
    _mapping,
)
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks


class ProductIdentityMixin(ProductSyncBase):
    """Resolve provider competitions, teams and matches to canonical identifiers."""

    def _mapped_competition_id(self, provider_competition_id: str) -> UUID | None:
        return _competition(
            IdentityResolver(self.connection).provider_competition(
                PROVIDER_CODE, provider_competition_id
            )
        )

    def _existing_competition_id(self, provider_competition_id: str) -> UUID | None:
        return _competition(
            IdentityResolver(self.connection).provider_competition(
                PROVIDER_CODE,
                provider_competition_id,
                origin_id=stable_id("competition", PROVIDER_CODE, provider_competition_id),
            )
        )

    @staticmethod
    def _competition_scope_matches(
        cname: str, cgeo: str, target_slug: str, is_international: bool, target_key: Any
    ) -> bool:
        cnorm = normalize_canonical_competition("", cname, cgeo)
        cgeo_val = (cnorm.geographic_scope or cgeo or "").strip()
        cslug = country_slug(cgeo_val)
        scope_ok = (
            not cslug and cgeo_val.casefold() in {"international", "world"}
            if is_international
            else cslug == target_slug
        )
        return scope_ok and competition_name_key(cnorm.name) == target_key

    def _match_existing_canonical_competition(
        self, raw_name: str, raw_country: str | None
    ) -> UUID | None:
        norm = normalize_canonical_competition(PROVIDER_CODE, raw_name, raw_country)
        if not norm.name:
            return None
        geo_value = (norm.geographic_scope or norm.country or "").strip()
        target_slug = country_slug(geo_value)
        is_international = not target_slug and geo_value.casefold() in {"international", "world"}
        if not target_slug and not is_international:
            return None
        target_key = competition_name_key(norm.name)
        if not target_key.words or (
            is_international and len(target_key.words) < 2 and target_key.confederation is None
        ):
            return None
        has_aliases = self.connection.execute(
            "SELECT to_regclass('football.canonical_competition_aliases') IS NOT NULL"
        ).fetchone()
        if has_aliases and has_aliases[0] and target_slug:
            aliased = CompetitionAliases.load(self.connection).roots(
                norm.name, target_slug, PROVIDER_CODE
            )
            if len(aliased) == 1:
                return next(iter(aliased))
            if len(aliased) > 1:
                return None
        has_retired = self.connection.execute(
            "SELECT to_regprocedure('football.product_competition_retired(uuid)') IS NOT NULL"
        ).fetchone()
        sql = (
            """
            SELECT football.product_competition_root(c.competition_id),
                   c.name, COALESCE(c.geographic_scope, c.country, '')
            FROM football.product_competitions c
            WHERE c.metadata_status = 'VERIFIED'
              AND NOT football.product_competition_retired(c.competition_id)
              AND NOT EXISTS (
                  SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id
              )
            """
            if (has_retired and has_retired[0])
            else """
            SELECT competition_id, name, COALESCE(geographic_scope, country, '')
            FROM football.product_competitions
            WHERE metadata_status = 'VERIFIED'
            """
        )
        matched = {
            cast(UUID, cid)
            for cid, cname, cgeo in self.connection.execute(sql).fetchall()
            if self._competition_scope_matches(
                cname, cgeo, target_slug, is_international, target_key
            )
        }
        return next(iter(matched)) if len(matched) == 1 else None

    def _competition_id(
        self,
        provider_competition_id: str,
        snapshot_id: UUID,
        *,
        raw_name: str | None = None,
        raw_country: str | None = None,
    ) -> UUID:
        cache: dict[str, UUID] | None = getattr(self, "_competition_id_cache", None)
        if cache is None:
            cache = {}
            self._competition_id_cache = cache
        cached = cache.get(provider_competition_id)
        if cached is not None:
            return cached
        found = self._mapped_competition_id(provider_competition_id)
        if found is not None:
            cache[provider_competition_id] = found
            return found
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        found = self._mapped_competition_id(provider_competition_id)
        if found is not None:
            cache[provider_competition_id] = found
            return found
        existing = self._existing_competition_id(provider_competition_id)
        if existing is None and raw_name:
            existing = self._match_existing_canonical_competition(raw_name, raw_country)
        competition_id = (
            existing
            if existing is not None
            else stable_id("competition", PROVIDER_CODE, provider_competition_id)
        )
        with self.connection.cursor() as cursor:
            if existing is None:
                cursor.execute(
                    "INSERT INTO football.competitions (id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (competition_id,),
                )
            cursor.execute(
                """
                INSERT INTO football.competition_provider_mappings (
                    competition_id, provider_id, provider_competition_id, first_seen_at,
                    last_seen_at, mapping_method, mapping_confidence, source_snapshot_id
                ) SELECT %s, id, %s, clock_timestamp(), clock_timestamp(),
                    'deterministic', 1.0, %s FROM football.providers WHERE code = %s
                ON CONFLICT DO NOTHING
                """,
                (competition_id, provider_competition_id, snapshot_id, PROVIDER_CODE),
            )
        # A concurrent first-seen admission may have won the provider-scope constraint.
        resolved = self._mapped_competition_id(provider_competition_id) or competition_id
        cache[provider_competition_id] = resolved
        return resolved

    def _team_id(
        self,
        row: Mapping[str, Any],
        country: str,
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        create_missing: bool = True,
    ) -> UUID | None:
        provider_team_id = str(_integer(row, "id"))
        normalized_name = normalize_team_name(str(row["name"]))
        team_cache: dict[tuple[str, str], UUID] | None = getattr(self, "_team_id_cache", None)
        if team_cache is None:
            team_cache = {}
            self._team_id_cache = team_cache
        cache_key = (provider_team_id, normalized_name)
        cached = team_cache.get(cache_key)
        if cached is not None:
            return cached
        origin = stable_id("team", PROVIDER_CODE, provider_team_id)
        found = (
            IdentityResolver(self.connection)
            .provider_team(PROVIDER_CODE, provider_team_id, at=observed_at, origin_id=origin)
            .canonical_id
        )
        if found is None and not create_missing:
            return None
        team_id = found if found is not None else origin
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.teams (id, entity_kind)
                VALUES (%s, 'club') ON CONFLICT DO NOTHING
                """,
                (team_id,),
            )
            cursor.execute(
                """
                INSERT INTO football.product_teams (team_id, name, country, crest_url, updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (team_id) DO UPDATE SET
                    name = COALESCE(NULLIF(football.product_teams.name, ''), EXCLUDED.name),
                    crest_url = COALESCE(football.product_teams.crest_url, EXCLUDED.crest_url),
                    updated_at = GREATEST(football.product_teams.updated_at, EXCLUDED.updated_at)
                """,
                (team_id, row["name"], country or None, row.get("logo"), observed_at),
            )
            cursor.execute(
                """
                INSERT INTO football.product_team_aliases (
                    provider_code, provider_team_id, normalized_name, country, team_id
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (provider_code, provider_team_id) DO UPDATE SET
                    normalized_name = EXCLUDED.normalized_name,
                    country = EXCLUDED.country,
                    team_id = EXCLUDED.team_id
                """,
                (PROVIDER_CODE, provider_team_id, normalized_name, country or None, team_id),
            )
        self._reconcile_team_provider_mapping(team_id, provider_team_id, snapshot_id, observed_at)
        team_cache[cache_key] = team_id
        return team_id

    def _reconcile_team_provider_mapping(
        self,
        team_id: UUID,
        provider_team_id: str,
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE football.team_provider_mappings mapping
                SET valid_to = %s, last_seen_at = GREATEST(last_seen_at, %s)
                FROM football.providers provider
                WHERE mapping.provider_id = provider.id
                  AND provider.code = %s
                  AND mapping.provider_team_id = %s
                  AND mapping.valid_to IS NULL
                  AND mapping.team_id <> %s
                """,
                (observed_at, observed_at, PROVIDER_CODE, provider_team_id, team_id),
            )
            cursor.execute(
                """
                INSERT INTO football.team_provider_mappings (
                    team_id, provider_id, provider_team_id, valid_from,
                    first_seen_at, last_seen_at, mapping_method,
                    mapping_confidence, source_snapshot_id
                ) SELECT %s, provider.id, %s, %s, %s, %s,
                    'deterministic', 1.0, %s
                FROM football.providers provider
                WHERE provider.code = %s
                  AND NOT EXISTS (
                      SELECT 1 FROM football.team_provider_mappings existing
                      WHERE existing.provider_id = provider.id
                        AND existing.provider_team_id = %s
                        AND existing.valid_to IS NULL
                  )
                """,
                (
                    team_id,
                    provider_team_id,
                    observed_at,
                    observed_at,
                    observed_at,
                    snapshot_id,
                    PROVIDER_CODE,
                    provider_team_id,
                ),
            )

    def _fallback_competition_mapping(
        self, code: str, competition_id: UUID, snapshot_id: UUID, observed_at: datetime
    ) -> None:
        self.connection.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   valid_from, first_seen_at, last_seen_at,
                   mapping_method, mapping_confidence, source_snapshot_id)
               SELECT %s, p.id, %s, clock_timestamp(), %s, %s, 'explicit_crosswalk', 1, %s
               FROM football.providers p WHERE p.code = %s AND NOT EXISTS (
                   SELECT 1 FROM football.competition_provider_mappings m
                   WHERE m.provider_id = p.id AND m.provider_competition_id = %s
                     AND m.valid_to IS NULL)
               ON CONFLICT DO NOTHING""",
            (
                competition_id,
                code,
                observed_at,
                observed_at,
                snapshot_id,
                FALLBACK_PROVIDER_CODE,
                code,
            ),
        )

    def _fallback_team_id(
        self,
        row: Mapping[str, Any],
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> UUID:
        provider_team_id = str(_integer(row, "id"))
        normalized_name = normalize_team_name(str(row["name"]))
        # Read like every other provider: mapping, alias, then origin, through merges.
        origin = stable_id("team", FALLBACK_PROVIDER_CODE, provider_team_id)
        found = (
            IdentityResolver(self.connection)
            .provider_team(
                FALLBACK_PROVIDER_CODE, provider_team_id, at=observed_at, origin_id=origin
            )
            .canonical_id
        )
        team_id = found if found is not None else origin
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.teams (id, entity_kind)
                VALUES (%s, 'club') ON CONFLICT DO NOTHING
                """,
                (team_id,),
            )
            cursor.execute(
                """
                INSERT INTO football.product_teams (team_id, name, crest_url, updated_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (team_id) DO UPDATE SET
                    crest_url = COALESCE(EXCLUDED.crest_url, football.product_teams.crest_url),
                    updated_at = EXCLUDED.updated_at
                """,
                (team_id, row["name"], row.get("crest"), observed_at),
            )
            cursor.execute(
                """
                INSERT INTO football.product_team_aliases (
                    provider_code, provider_team_id, normalized_name, team_id
                ) VALUES (%s, %s, %s, %s)
                ON CONFLICT (provider_code, provider_team_id) DO NOTHING
                """,
                (FALLBACK_PROVIDER_CODE, provider_team_id, normalized_name, team_id),
            )
            cursor.execute(
                """
                INSERT INTO football.team_provider_mappings (
                    team_id, provider_id, provider_team_id, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                ) SELECT %s, id, %s, %s, %s, 'deterministic',
                    1.0, %s FROM football.providers p
                WHERE p.code = %s AND NOT EXISTS (
                    SELECT 1 FROM football.team_provider_mappings existing
                    WHERE existing.provider_id = p.id
                      AND existing.provider_team_id = %s
                )
                ON CONFLICT DO NOTHING
                """,
                (
                    team_id,
                    provider_team_id,
                    observed_at,
                    observed_at,
                    snapshot_id,
                    FALLBACK_PROVIDER_CODE,
                    provider_team_id,
                ),
            )
        return team_id

    def _ensure_match_mapping(
        self,
        cursor: Any,
        match_id: UUID,
        provider_match_id: str,
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO football.match_provider_mappings (
                match_id, provider_id, provider_match_id, first_seen_at, last_seen_at,
                mapping_method, mapping_confidence, source_snapshot_id
            ) SELECT %s, id, %s, %s, %s, 'deterministic', 1.0, %s
              FROM football.providers p
             WHERE p.code = %s
               AND NOT EXISTS (
                   SELECT 1 FROM football.match_provider_mappings existing
                   WHERE existing.provider_id = p.id AND existing.provider_match_id = %s
               )
            ON CONFLICT DO NOTHING
            """,
            (
                match_id,
                provider_match_id,
                observed_at,
                observed_at,
                snapshot_id,
                PROVIDER_CODE,
                provider_match_id,
            ),
        )

    def _mapped_match_id(self, provider_code: str, provider_match_id: str) -> UUID | None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT mapping.match_id
                FROM football.match_provider_mappings mapping
                JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = %s AND mapping.provider_match_id = %s
                  AND mapping.valid_to IS NULL
                  AND (mapping.valid_from IS NULL OR mapping.valid_from <= clock_timestamp())
                """,
                (provider_code, provider_match_id),
            )
            found = cursor.fetchone()
        return cast(UUID, found[0]) if found is not None else None

    def _ensure_provider_match_mapping(
        self,
        cursor: Any,
        match_id: UUID,
        provider_match_id: str,
        snapshot_id: UUID,
        observed_at: datetime,
        provider_code: str,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO football.match_provider_mappings (
                match_id, provider_id, provider_match_id, first_seen_at, last_seen_at,
                mapping_method, mapping_confidence, source_snapshot_id
            ) SELECT %s, id, %s, %s, %s, 'deterministic', 1.0, %s
              FROM football.providers p
             WHERE p.code = %s
               AND NOT EXISTS (
                   SELECT 1 FROM football.match_provider_mappings existing
                   WHERE existing.provider_id = p.id AND existing.provider_match_id = %s
               )
            ON CONFLICT DO NOTHING
            """,
            (
                match_id,
                provider_match_id,
                observed_at,
                observed_at,
                snapshot_id,
                provider_code,
                provider_match_id,
            ),
        )

    def _competition_exists(self, competition_id: UUID) -> bool:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM football.product_competitions WHERE competition_id = %s",
                (competition_id,),
            )
            return cursor.fetchone() is not None

    def _ensure_season(self, competition_id: UUID, season_id: UUID) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.seasons (id, competition_id)
                VALUES (%s, %s) ON CONFLICT DO NOTHING
                """,
                (season_id, competition_id),
            )

    def _store_fixture_competition(
        self,
        row: Mapping[str, Any],
        competition_id: UUID,
        observed_at: datetime,
    ) -> None:
        league = _mapping(row, "league")
        normalized_comp = normalize_canonical_competition(
            PROVIDER_CODE,
            str(league["name"]),
            str(league.get("country") or "World"),
        )
        season = int(league["season"])
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.product_competitions (
                    competition_id, name, country, continent, division, competition_type,
                    season_label, fixtures_available, results_available, standings_available,
                    h2h_available, forecast_available, xg_available, team_stats_available,
                    availability_status, source_roles, updated_at, geographic_scope
                ) VALUES (%s, %s, %s, %s, %s, 'LEAGUE', %s, true, true, %s,
                    false, false, false, false, 'NOT_ENOUGH_HISTORY', %s::jsonb, %s, %s)
                ON CONFLICT (competition_id) DO NOTHING
                """,
                (
                    competition_id,
                    normalized_comp.name,
                    normalized_comp.country,
                    normalized_comp.continent,
                    inferred_division(normalized_comp.name, "League"),
                    str(season),
                    bool(league.get("standings")),
                    json.dumps({"fixtures": [PROVIDER_CODE], "results": [PROVIDER_CODE]}),
                    observed_at,
                    db_geographic_scope(normalized_comp.geographic_scope),
                ),
            )


def _competition(decision: Decision) -> UUID | None:
    """A mapped competition, refusing mappings that name two competitions."""
    if decision.outcome is Outcome.CONFLICTING:
        raise ValueError(f"conflicting competition mappings for {decision.subject}")
    return decision.canonical_id
