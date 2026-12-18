"""Provider-neutral persistence for bulk historical result imports."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from psycopg import Connection

from football.identity.names import normalize_team_name
from football.product.competition_geography import (
    canonical_geographic_scope,
    db_geographic_scope,
    normalize_geography,
)
from football.product.competition_identity import normalize_canonical_competition
from football.product.domain import sha256_json, stable_id
from football.product.fixture_deletion import deleted_fixture
from football.product.historical_manifest import verify_manifest
from football.product.identity_admission import verify_source_identifier
from football.product.identity_crosswalks import (
    COMPETITION_CROSSWALKS,
    canonical_team_provider_identity,
)
from football.product.identity_trust import origin_id
from football.product.season_identity import competition_season_label
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks
from football.storage.raw import ImmutableFileStore

KickoffPrecision = Literal["EXACT", "DATE_ONLY"]
ImportResult = Literal[
    "inserted", "existing", "conflict", "identity_conflict", "kickoff_revision", "mapping_failure"
]


@dataclass(frozen=True, slots=True)
class HistoricalMatch:
    provider_match_id: str
    provider_competition_id: str
    competition_name: str
    country: str
    division: int | None
    season: str
    home_team_id: str
    home_team_name: str
    away_team_id: str
    away_team_name: str
    kickoff_at: datetime
    kickoff_precision: KickoffPrecision
    home_goals: int
    away_goals: int
    source_path: str
    # IDs an earlier parser gave this match. A mapping found under one is carried to
    # provider_match_id only when the same match is behind it.
    previous_provider_match_ids: tuple[str, ...] = ()


@dataclass(slots=True)
class BackfillSummary:
    provider: str
    source_revision: str = ""
    resources_discovered: int = 0
    resources_changed: int = 0
    resources_cached: int = 0
    csv_files: int = 0
    zip_files: int = 0
    seasons: int = 0
    competitions: int = 0
    matches_parsed: int = 0
    matches_inserted: int = 0
    matches_existing: int = 0
    team_mappings_created: int = 0
    competition_mappings_created: int = 0
    mapping_failures: int = 0
    result_conflicts: int = 0
    identity_conflicts: int = 0
    kickoff_revisions: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def record_result(self, result: str) -> None:
        if result == "inserted":
            self.matches_inserted += 1
        elif result == "existing":
            self.matches_existing += 1
        elif result == "conflict":
            self.result_conflicts += 1
        elif result == "identity_conflict":
            self.identity_conflicts += 1
        elif result == "kickoff_revision":
            self.kickoff_revisions += 1
        else:
            self.mapping_failures += 1


def cache_resource(source: Path, cache_root: Path, provider: str, revision: str) -> Path:
    payload = source.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    suffix = source.suffix.casefold() or ".bin"
    destination = cache_root / provider / revision / f"{digest}{suffix}"
    ImmutableFileStore(cache_root).publish(str(destination.relative_to(cache_root)), payload)
    return destination


class HistoricalBackfillStore:
    """Persist complete results while preserving canonical identities and provenance."""

    def __init__(
        self,
        connection: Connection[Any],
        provider_code: str,
        provider_name: str,
        parser_version: str,
        *,
        data_root: Path = Path(".local/football-data"),
    ) -> None:
        self.connection = connection
        self.provider_code = provider_code
        self.provider_name = provider_name
        self.parser_version = parser_version
        self.data_root = data_root
        self.competition_mappings_created = 0
        self.team_mappings_created = 0
        self._geography_checked: set[UUID] = set()
        self._geography_schema_available: bool | None = None
        self._competition_root_available: bool | None = None

    def ensure_snapshot(
        self,
        *,
        source_identity: str,
        source_revision: str,
        acquired_at: datetime,
        manifest_path: str,
        repository: str | None = None,
        git_sha: str | None = None,
    ) -> UUID:
        manifest, manifest_sha = verify_manifest(
            self.data_root, manifest_path, self.provider_code, source_identity, source_revision
        )
        acquired_at = datetime.fromisoformat(manifest["acquired_at"])
        # Version new registrations rather than replacing pathname-hashed legacy evidence.
        registered_revision = f"manifest-v1:{source_revision}:{manifest_sha}"
        provider_id = self._ensure_provider()
        snapshot_id = stable_id(
            "source-snapshot", self.provider_code, source_identity, registered_revision
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.source_snapshots (
                    id, provider_id, source_identity, source_revision, repository, git_sha,
                    acquired_at, manifest_path, manifest_sha256, status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'validated')
                ON CONFLICT (provider_id, source_identity, source_revision) DO NOTHING
                """,
                (
                    snapshot_id,
                    provider_id,
                    source_identity,
                    registered_revision,
                    repository,
                    git_sha,
                    acquired_at,
                    manifest_path,
                    manifest_sha,
                ),
            )
            cursor.execute(
                """SELECT manifest_path, manifest_sha256, acquired_at
                   FROM football.source_snapshots WHERE id = %s""",
                (snapshot_id,),
            )
            if cursor.fetchone() != (manifest_path, manifest_sha, acquired_at):
                raise ValueError("immutable historical snapshot registration conflict")
        return snapshot_id

    def resource_already_imported(self, provider_path: str, sha256: str) -> bool:
        """These bytes were fully imported by the current parser."""
        return self._imported(provider_path, sha256)

    def resource_path_already_imported(self, provider_path: str) -> bool:
        """Some bytes at this path were fully imported by the current parser."""
        return self._imported(provider_path, None)

    def _imported(self, provider_path: str, sha256: str | None) -> bool:
        # A resource imported by an older parser is read again: its stored rows were
        # never re-parsed otherwise (provider-integrity-center.md, PR 10). A missing
        # progress row is a legacy import by the resource's own parser.
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1
                FROM football.source_resources resource
                JOIN football.source_snapshots snapshot
                  ON snapshot.id = resource.source_snapshot_id
                JOIN football.providers provider ON provider.id = snapshot.provider_id
                LEFT JOIN football.product_history_resource_imports progress
                  ON progress.source_resource_id = resource.id
                WHERE provider.code = %s AND resource.provider_path = %s
                  AND (%s::text IS NULL OR resource.sha256 = %s)
                  AND resource.parse_status = 'parsed'
                  AND resource.validation_status IN ('valid', 'warnings')
                  AND (progress.source_resource_id IS NULL OR progress.completed_at IS NOT NULL)
                  AND COALESCE(progress.parser_version, resource.parser_version) = %s
                LIMIT 1
                """,
                (self.provider_code, provider_path, sha256, sha256, self.parser_version),
            )
            return cursor.fetchone() is not None

    def record_resource(
        self,
        *,
        snapshot_id: UUID,
        provider_path: str,
        payload: bytes,
        media_type: str,
        acquired_at: datetime,
        warnings: bool = False,
        import_pending: bool = False,
    ) -> UUID:
        digest = hashlib.sha256(payload).hexdigest()
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT source_identity, source_revision, manifest_path, manifest_sha256
                   FROM football.source_snapshots WHERE id = %s""",
                (snapshot_id,),
            )
            snapshot = cursor.fetchone()
        if snapshot is None or not snapshot[1].startswith("manifest-v1:"):
            raise ValueError("historical resource requires a byte-verifiable manifest")
        revision = snapshot[1].removeprefix("manifest-v1:").rsplit(":", 1)[0]
        manifest, actual_sha = verify_manifest(
            self.data_root, snapshot[2], self.provider_code, snapshot[0], revision
        )
        if actual_sha != snapshot[3] or not any(
            item["provider_path"] == provider_path
            and item["sha256"] == digest
            and item["size_bytes"] == len(payload)
            for item in manifest["resources"]
        ):
            raise ValueError("historical resource is absent from its registered manifest")
        acquired_at = datetime.fromisoformat(manifest["acquired_at"])
        resource_id = stable_id("source-resource", snapshot_id, provider_path, digest)
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.source_resources (
                    id, source_snapshot_id, provider_path, sha256, size_bytes, media_type,
                    parse_status, validation_status, acquired_at, parser_version
                ) VALUES (%s, %s, %s, %s, %s, %s, 'parsed', %s, %s, %s)
                ON CONFLICT (source_snapshot_id, provider_path) DO NOTHING
                """,
                (
                    resource_id,
                    snapshot_id,
                    provider_path,
                    digest,
                    len(payload),
                    media_type,
                    "warnings" if warnings else "valid",
                    acquired_at,
                    self.parser_version,
                ),
            )
            cursor.execute(
                """SELECT sha256, size_bytes, media_type FROM football.source_resources
                   WHERE source_snapshot_id = %s AND provider_path = %s""",
                (snapshot_id, provider_path),
            )
            if cursor.fetchone() != (digest, len(payload), media_type):
                raise ValueError("immutable historical resource registration conflict")
        if import_pending:
            # A newer parser restarts a finished import; an unfinished one by the same
            # parser resumes.
            self.connection.execute(
                """
                INSERT INTO football.product_history_resource_imports AS progress
                    (source_resource_id, parser_version)
                VALUES (%s, %s)
                ON CONFLICT (source_resource_id) DO UPDATE
                SET parser_version = EXCLUDED.parser_version,
                    started_at = clock_timestamp(), completed_at = NULL
                WHERE progress.parser_version IS DISTINCT FROM EXCLUDED.parser_version
                """,
                (resource_id, self.parser_version),
            )
        return resource_id

    def complete_resource_import(self, resource_id: UUID) -> None:
        """Mark a source cached only after every bounded match import has committed."""
        self.connection.execute(
            "UPDATE football.product_history_resource_imports SET completed_at=clock_timestamp() "
            "WHERE source_resource_id=%s AND completed_at IS NULL",
            (resource_id,),
        )

    def import_match(
        self, match: HistoricalMatch, snapshot_id: UUID, observed_at: datetime
    ) -> ImportResult:
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        competition_id, competition_created = self._competition_id(match, snapshot_id, observed_at)
        if competition_id is None:
            return "mapping_failure"
        self._ensure_geography(competition_id, match)
        home_id, _ = self._team_id(
            match.home_team_id,
            match.home_team_name,
            match.country,
            snapshot_id,
            observed_at,
        )
        away_id, _ = self._team_id(
            match.away_team_id,
            match.away_team_name,
            match.country,
            snapshot_id,
            observed_at,
        )
        if home_id is None or away_id is None or home_id == away_id:
            return "mapping_failure"
        mapped = self._mapped_match(match.provider_match_id) or self._carry_previous_mapping(
            match, snapshot_id, observed_at, (competition_id, home_id, away_id)
        )
        if mapped is not None:
            return self._mapped_result(
                match, snapshot_id, observed_at, mapped, (competition_id, home_id, away_id)
            )
        existing = self._existing_match(match, competition_id, home_id, away_id)
        if existing is not None:
            return self._reuse_history_match(match, snapshot_id, observed_at, existing)
        collisions = self._team_timestamp_collisions(match.kickoff_at, home_id, away_id)
        if collisions:
            safe_alias = [
                row
                for row in collisions
                if row[1:]
                == (
                    competition_id,
                    home_id,
                    away_id,
                    match.home_goals,
                    match.away_goals,
                )
            ]
            if len(collisions) == 1 and len(safe_alias) == 1:
                self._ensure_match_mapping(
                    safe_alias[0][0], match.provider_match_id, snapshot_id, observed_at
                )
                return "existing"
            self._record_identity_conflict(
                match,
                snapshot_id,
                observed_at,
                tuple(row[0] for row in collisions),
                "TEAM_TIMESTAMP_CONFLICT",
            )
            return "identity_conflict"
        kickoff = match.kickoff_at.astimezone(UTC)
        season_label = competition_season_label(
            self.connection, competition_id, kickoff, match.season
        )
        season_id = stable_id("season", competition_id, season_label)
        fixture_id = stable_id(
            "bulk-history-match",
            competition_id,
            match.season,
            kickoff.date() if match.kickoff_precision == "DATE_ONLY" else kickoff.isoformat(),
            home_id,
            away_id,
        )
        with self.connection.cursor() as cursor:
            # A copy removed by governed deletion lives on its survivor.
            if survivor := deleted_fixture(cursor, fixture_id):
                self._ensure_match_mapping(
                    survivor, match.provider_match_id, snapshot_id, observed_at, cursor=cursor
                )
                return "existing"
            cursor.execute(
                "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s) "
                "ON CONFLICT DO NOTHING",
                (season_id, competition_id),
            )
            cursor.execute(
                """
                INSERT INTO football.matches (id, competition_id, season_id)
                VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                """,
                (fixture_id, competition_id, season_id),
            )
            self._ensure_match_mapping(
                fixture_id, match.provider_match_id, snapshot_id, observed_at, cursor=cursor
            )
            cursor.execute(
                """
                INSERT INTO football.product_team_match_history (
                    fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                    home_goals, away_goals, source_provider_code, source_snapshot_id,
                    source_kickoff_precision
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (fixture_id) DO NOTHING
                """,
                (
                    fixture_id,
                    competition_id,
                    home_id,
                    away_id,
                    kickoff,
                    match.home_goals,
                    match.away_goals,
                    self.provider_code,
                    snapshot_id,
                    match.kickoff_precision,
                ),
            )
            inserted = cursor.rowcount == 1
            cursor.execute(
                """
                UPDATE football.product_competitions
                SET results_available = true, h2h_available = true,
                    team_stats_available = true,
                    source_roles = jsonb_set(
                        jsonb_set(
                            jsonb_set(source_roles, '{results}',
                                COALESCE(source_roles->'results', '[]'::jsonb)
                                || to_jsonb(%s::text)),
                            '{h2h}', COALESCE(source_roles->'h2h', '[]'::jsonb)
                                || to_jsonb(%s::text)),
                        '{team_stats}', '["matchforge_results"]'::jsonb),
                    updated_at = GREATEST(updated_at, %s)
                WHERE competition_id = %s
                """,
                (self.provider_code, self.provider_code, observed_at, competition_id),
            )
        _ = competition_created
        return "inserted" if inserted else "existing"

    def _reuse_history_match(
        self,
        match: HistoricalMatch,
        snapshot_id: UUID,
        observed_at: datetime,
        existing: tuple[UUID, int, int, str, UUID],
    ) -> Literal["existing", "conflict", "identity_conflict"]:
        fixture_id, home_goals, away_goals, provider_code, existing_snapshot = existing
        if provider_code != self.provider_code:
            self._record_identity_conflict(
                match, snapshot_id, observed_at, (fixture_id,), "UNREVIEWED_CROSS_PROVIDER_FIXTURE"
            )
            return "identity_conflict"
        self._ensure_match_mapping(fixture_id, match.provider_match_id, snapshot_id, observed_at)
        if (home_goals, away_goals) != (match.home_goals, match.away_goals):
            self._record_conflict(
                fixture_id,
                provider_code,
                home_goals,
                away_goals,
                existing_snapshot,
                match,
                snapshot_id,
            )
            return "conflict"
        return "existing"

    def _ensure_geography(self, competition_id: UUID, match: HistoricalMatch) -> None:
        if competition_id in self._geography_checked:
            return
        if self._geography_schema_available is None:
            schema = self.connection.execute(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                "WHERE table_schema='football' AND table_name='product_competitions' "
                "AND column_name='geographic_scope')"
            ).fetchone()
            self._geography_schema_available = bool(schema and schema[0])
        # Populated migration rehearsals seed history using the pre-geography schema.
        if not self._geography_schema_available:
            return
        scope = db_geographic_scope(
            canonical_geographic_scope(
                self.provider_code, match.provider_competition_id, match.country
            )
        )
        if scope is None:
            raise ValueError("CANONICAL_FIXTURE_GEOGRAPHY_REQUIRED")
        existing = self.connection.execute(
            "SELECT geographic_scope,country FROM football.product_competitions "
            "WHERE competition_id=%s",
            (competition_id,),
        ).fetchone()
        if existing and existing[0] is not None:
            existing_norm, _ = normalize_geography(existing[0])
            target_norm, _ = normalize_geography(scope)
            scopes_differ = (
                existing_norm != target_norm
                if (existing_norm is not None or target_norm is not None)
                else existing[0] != scope
            )
            if scopes_differ:
                native_legacy = existing[1] == "World" and competition_id == origin_id(
                    "competition", self.provider_code, match.provider_competition_id, existing[1]
                )
                if not native_legacy:
                    raise ValueError("conflicting canonical competition geography")
        self.connection.execute(
            "UPDATE football.product_competitions SET geographic_scope=%s "
            "WHERE competition_id=%s AND geographic_scope IS DISTINCT FROM %s",
            (scope, competition_id, scope),
        )
        self._geography_checked.add(competition_id)

    def _insert_product_competition(
        self,
        cursor: Any,
        competition_id: UUID,
        normalized_comp: Any,
        match: HistoricalMatch,
        observed_at: datetime,
    ) -> None:
        if self._geography_schema_available is None:
            schema = cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                "WHERE table_schema='football' AND table_name='product_competitions' "
                "AND column_name='geographic_scope')"
            ).fetchone()
            self._geography_schema_available = bool(schema and schema[0])
        roles_json = json.dumps(
            {
                "fixtures": [],
                "results": [self.provider_code],
                "standings": [],
                "h2h": [self.provider_code],
                "team_stats": ["matchforge_results"],
            }
        )
        country_value = (
            "World"
            if (match.country or "World").strip().casefold() == "world"
            and normalized_comp.country == "International"
            else normalized_comp.country
        )
        if self._geography_schema_available:
            cursor.execute(
                """
                INSERT INTO football.product_competitions (
                    competition_id, name, country, continent, division, competition_type,
                    season_label, results_available, availability_status,
                    source_roles, updated_at, geographic_scope
                ) VALUES (%s, %s, %s, %s, %s, 'LEAGUE', %s, true,
                    'NO_FIXTURES', %s::jsonb, %s, %s)
                ON CONFLICT (competition_id) DO NOTHING
                """,
                (
                    competition_id,
                    normalized_comp.name,
                    country_value,
                    normalized_comp.continent,
                    match.division,
                    match.season,
                    roles_json,
                    observed_at,
                    db_geographic_scope(normalized_comp.geographic_scope),
                ),
            )
        else:
            cursor.execute(
                """
                INSERT INTO football.product_competitions (
                    competition_id, name, country, continent, division, competition_type,
                    season_label, results_available, availability_status,
                    source_roles, updated_at
                ) VALUES (%s, %s, %s, %s, %s, 'LEAGUE', %s, true,
                    'NO_FIXTURES', %s::jsonb, %s)
                ON CONFLICT (competition_id) DO NOTHING
                """,
                (
                    competition_id,
                    normalized_comp.name,
                    country_value,
                    normalized_comp.continent,
                    match.division,
                    match.season,
                    roles_json,
                    observed_at,
                ),
            )

    def _competition_id(
        self, match: HistoricalMatch, snapshot_id: UUID, observed_at: datetime
    ) -> tuple[UUID | None, bool]:
        if self._competition_root_available is None:
            root_fn = self.connection.execute(
                "SELECT to_regprocedure('football.product_competition_root(uuid)') IS NOT NULL"
            ).fetchone()
            self._competition_root_available = bool(root_fn and root_fn[0])
        comp_expr = (
            "football.product_competition_root(mapping.competition_id)"
            if self._competition_root_available
            else "mapping.competition_id"
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT {comp_expr}
                FROM football.competition_provider_mappings mapping
                JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = %s AND mapping.provider_competition_id = %s
                  AND mapping.valid_to IS NULL
                ORDER BY mapping.first_seen_at LIMIT 1
                """,
                (self.provider_code, match.provider_competition_id),
            )
            found = cursor.fetchone()
            if found is not None:
                return cast(UUID, found[0]), False
            crosswalk = COMPETITION_CROSSWALKS.get(self.provider_code, {}).get(
                match.provider_competition_id
            )
            if crosswalk is not None:
                cursor.execute(
                    f"""
                    SELECT {comp_expr}
                    FROM football.competition_provider_mappings mapping
                    JOIN football.providers provider ON provider.id = mapping.provider_id
                    WHERE provider.code = %s AND mapping.provider_competition_id = %s
                      AND mapping.valid_to IS NULL
                    ORDER BY mapping.first_seen_at LIMIT 1
                    """,
                    crosswalk,
                )
                mapped = cursor.fetchone()
                if mapped is not None:
                    candidates = [
                        (mapped[0], match.competition_name, match.country, match.division)
                    ]
                else:
                    candidates = []
            else:
                candidates = []
        if len(candidates) > 1:
            return None, False
        competition_id = (
            cast(UUID, candidates[0][0])
            if candidates
            else stable_id(
                "competition",
                self.provider_code,
                match.provider_competition_id,
                match.country,
            )
        )
        mapping_method = "explicit_crosswalk" if candidates else "deterministic"
        provider_id = self._provider_id()
        normalized_comp = normalize_canonical_competition(
            self.provider_code, match.competition_name, match.country or "World"
        )
        with self.connection.cursor() as cursor:
            if self._competition_root_available:
                root_row = cursor.execute(
                    "SELECT football.product_competition_root(%s)", (competition_id,)
                ).fetchone()
                if root_row is not None and root_row[0] is not None:
                    competition_id = cast(UUID, root_row[0])
            cursor.execute(
                "INSERT INTO football.competitions (id) VALUES (%s) ON CONFLICT DO NOTHING",
                (competition_id,),
            )
            if not candidates:
                self._insert_product_competition(
                    cursor, competition_id, normalized_comp, match, observed_at
                )
            cursor.execute(
                """
                INSERT INTO football.competition_provider_mappings (
                    competition_id, provider_id, provider_competition_id, first_seen_at,
                    last_seen_at, mapping_method, mapping_confidence, source_snapshot_id
                ) SELECT %s, %s, %s, %s, %s, %s, 1.0, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM football.competition_provider_mappings
                    WHERE provider_id = %s AND provider_competition_id = %s
                )
                """,
                (
                    competition_id,
                    provider_id,
                    match.provider_competition_id,
                    observed_at,
                    observed_at,
                    mapping_method,
                    snapshot_id,
                    provider_id,
                    match.provider_competition_id,
                ),
            )
            self.competition_mappings_created += cursor.rowcount
        return competition_id, True

    def _team_id(
        self,
        provider_team_id: str,
        name: str,
        country: str,
        snapshot_id: UUID,
        observed_at: datetime,
    ) -> tuple[UUID | None, bool]:
        normalized = normalize_team_name(name)
        canonical_provider_identity = canonical_team_provider_identity(
            self.provider_code, provider_team_id
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT team_id FROM football.product_team_aliases
                WHERE provider_code = %s AND provider_team_id = %s
                """,
                (self.provider_code, provider_team_id),
            )
            found = cursor.fetchone()
            if found is not None and canonical_provider_identity is None:
                return cast(UUID, found[0]), False
        team_id = (
            stable_id("team", *canonical_provider_identity)
            if canonical_provider_identity is not None
            else stable_id("team", self.provider_code, provider_team_id, country)
        )
        mapping_method = (
            "explicit_crosswalk" if canonical_provider_identity is not None else "deterministic"
        )
        if (
            found is not None
            and found[0] != team_id
            and verify_source_identifier(
                self.connection,
                self.data_root,
                snapshot_id,
                self.provider_code,
                "team",
                provider_team_id,
                country,
            )
            is None
        ):
            return None, False
        provider_id = self._provider_id()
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
                INSERT INTO football.product_teams (team_id, name, country, updated_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (team_id) DO UPDATE SET updated_at = EXCLUDED.updated_at
                """,
                (team_id, name, country or None, observed_at),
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
                (self.provider_code, provider_team_id, normalized, country or None, team_id),
            )
            cursor.execute(
                """
                INSERT INTO football.team_provider_mappings (
                    team_id, provider_id, provider_team_id, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                ) SELECT %s, %s, %s, %s, %s, %s, 1.0, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM football.team_provider_mappings
                    WHERE provider_id = %s AND provider_team_id = %s
                )
                """,
                (
                    team_id,
                    provider_id,
                    provider_team_id,
                    observed_at,
                    observed_at,
                    mapping_method,
                    snapshot_id,
                    provider_id,
                    provider_team_id,
                ),
            )
            self.team_mappings_created += cursor.rowcount
            if canonical_provider_identity is not None:
                decision_at = datetime.now(UTC)
                cursor.execute(
                    """
                    UPDATE football.team_provider_mappings
                    SET valid_to = %s,
                        last_seen_at = GREATEST(last_seen_at, %s)
                    WHERE provider_id = %s AND provider_team_id = %s
                      AND valid_to IS NULL
                      AND (team_id <> %s OR mapping_method <> 'explicit_crosswalk')
                    """,
                    (decision_at, decision_at, provider_id, provider_team_id, team_id),
                )
                cursor.execute(
                    """INSERT INTO football.team_provider_mappings (
                       team_id, provider_id, provider_team_id, valid_from, first_seen_at,
                       last_seen_at, mapping_method, mapping_confidence, source_snapshot_id)
                       SELECT %s, %s, %s, %s, %s, %s, 'explicit_crosswalk', 1, %s
                       WHERE NOT EXISTS (SELECT 1 FROM football.team_provider_mappings
                           WHERE provider_id = %s AND provider_team_id = %s
                             AND valid_to IS NULL)""",
                    (
                        team_id,
                        provider_id,
                        provider_team_id,
                        decision_at,
                        decision_at,
                        decision_at,
                        snapshot_id,
                        provider_id,
                        provider_team_id,
                    ),
                )
        return team_id, found is None

    def _existing_match(
        self, match: HistoricalMatch, competition_id: UUID, home_id: UUID, away_id: UUID
    ) -> tuple[UUID, int, int, str, UUID] | None:
        kickoff = match.kickoff_at.astimezone(UTC)
        with self.connection.cursor() as cursor:
            if match.kickoff_precision == "DATE_ONLY":
                cursor.execute(
                    """
                    SELECT fixture_id, home_goals, away_goals, source_provider_code,
                           source_snapshot_id
                    FROM football.product_team_match_history
                    WHERE competition_id = %s AND home_team_id = %s AND away_team_id = %s
                      AND kickoff_at::date = %s
                    ORDER BY fixture_id
                    """,
                    (competition_id, home_id, away_id, kickoff.date()),
                )
            else:
                cursor.execute(
                    """
                    SELECT fixture_id, home_goals, away_goals, source_provider_code,
                           source_snapshot_id
                    FROM football.product_team_match_history
                    WHERE competition_id = %s AND home_team_id = %s AND away_team_id = %s
                      AND kickoff_at BETWEEN %s AND %s
                    ORDER BY ABS(EXTRACT(EPOCH FROM (kickoff_at - %s))), fixture_id
                    """,
                    (
                        competition_id,
                        home_id,
                        away_id,
                        kickoff - timedelta(hours=3),
                        kickoff + timedelta(hours=3),
                        kickoff,
                    ),
                )
            rows = cursor.fetchall()
        return cast(tuple[UUID, int, int, str, UUID], tuple(rows[0])) if len(rows) == 1 else None

    def _ensure_match_mapping(
        self,
        fixture_id: UUID,
        provider_match_id: str,
        snapshot_id: UUID,
        observed_at: datetime,
        *,
        cursor: Any | None = None,
    ) -> None:
        def execute(active: Any) -> None:
            provider_id = self._provider_id()
            active.execute(
                """
                INSERT INTO football.match_provider_mappings (
                    match_id, provider_id, provider_match_id, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                ) SELECT %s, %s, %s, %s, %s, 'deterministic', 1.0, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM football.match_provider_mappings
                    WHERE provider_id = %s AND provider_match_id = %s
                )
                """,
                (
                    fixture_id,
                    provider_id,
                    provider_match_id,
                    observed_at,
                    observed_at,
                    snapshot_id,
                    provider_id,
                    provider_match_id,
                ),
            )

        if cursor is not None:
            execute(cursor)
        else:
            with self.connection.cursor() as active:
                execute(active)

    def _mapped_match(self, provider_match_id: str) -> UUID | None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT mapping.match_id
                  FROM football.match_provider_mappings mapping
                  JOIN football.providers provider ON provider.id = mapping.provider_id
                 WHERE provider.code = %s AND mapping.provider_match_id = %s
                   AND mapping.valid_to IS NULL
                """,
                (self.provider_code, provider_match_id),
            )
            row = cursor.fetchone()
        return cast(UUID, row[0]) if row is not None else None

    def _history_facts(
        self, fixture_id: UUID
    ) -> tuple[UUID, UUID, UUID, datetime, int, int] | None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT competition_id, home_team_id, away_team_id, kickoff_at,
                       home_goals, away_goals
                  FROM football.product_team_match_history
                 WHERE fixture_id = %s
                """,
                (fixture_id,),
            )
            row = cursor.fetchone()
        return cast(tuple[UUID, UUID, UUID, datetime, int, int], tuple(row)) if row else None

    def _team_timestamp_collisions(
        self, kickoff_at: datetime, home_id: UUID, away_id: UUID
    ) -> tuple[tuple[UUID, UUID, UUID, UUID, int, int], ...]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT fixture_id, competition_id, home_team_id, away_team_id,
                       home_goals, away_goals
                  FROM football.product_team_match_history
                 WHERE kickoff_at = %s
                   AND (
                       home_team_id = ANY(%s::uuid[])
                       OR away_team_id = ANY(%s::uuid[])
                   )
                 ORDER BY fixture_id
                """,
                (kickoff_at.astimezone(UTC), [home_id, away_id], [home_id, away_id]),
            )
            rows = cursor.fetchall()
        return tuple(cast(tuple[UUID, UUID, UUID, UUID, int, int], tuple(row)) for row in rows)

    def _carry_previous_mapping(
        self,
        match: HistoricalMatch,
        snapshot_id: UUID,
        observed_at: datetime,
        identity: tuple[UUID, UUID, UUID],
    ) -> UUID | None:
        """Move a mapping from an earlier ID to the current one when it is the same match.

        Same competition, teams and score; the kickoff may differ and is then held for
        review by the caller. Another match now behind the earlier ID is ignored.
        """
        for previous in match.previous_provider_match_ids:
            fixture = self._mapped_match(previous)
            stored = self._history_facts(fixture) if fixture is not None else None
            if fixture is None or stored is None:
                continue
            if stored[:3] != identity or stored[4:] != (match.home_goals, match.away_goals):
                continue
            self._ensure_match_mapping(fixture, match.provider_match_id, snapshot_id, observed_at)
            self.connection.execute(
                """UPDATE football.match_provider_mappings
                   SET valid_to=greatest(clock_timestamp(),coalesce(valid_from,first_seen_at)
                                         + interval '1 microsecond')
                   WHERE provider_id=%s AND provider_match_id=%s AND valid_to IS NULL""",
                (self._provider_id(), previous),
            )
            return fixture
        return None

    def _mapped_result(
        self,
        match: HistoricalMatch,
        snapshot_id: UUID,
        observed_at: datetime,
        mapped: UUID,
        identity: tuple[UUID, UUID, UUID],
    ) -> ImportResult:
        """Compare a provider match already mapped to a fixture with its new reading."""
        stored = self._history_facts(mapped)
        if stored is None:
            return "mapping_failure"
        kickoff = match.kickoff_at.astimezone(UTC)
        incoming = (*identity, kickoff, match.home_goals, match.away_goals)
        if stored == incoming:
            return "existing"
        if stored[:3] + stored[4:] == incoming[:3] + incoming[4:]:
            if match.kickoff_precision == "DATE_ONLY" and stored[3].date() == kickoff.date():
                return "existing"  # The same date; the reading says nothing about the time.
            # Same match read again with another kickoff, typically by a newer parser.
            # Stored history is corrected only through provider-integrity remediation,
            # so the reading is recorded for review and the fixture is left unchanged.
            self._record_identity_conflict(
                match,
                snapshot_id,
                observed_at,
                (mapped,),
                "KICKOFF_REVISED",
                {
                    "stored_kickoff_at": stored[3].isoformat(),
                    "kickoff_precision": match.kickoff_precision,
                    "parser_version": self.parser_version,
                },
            )
            return "kickoff_revision"
        self._record_identity_conflict(
            match, snapshot_id, observed_at, (mapped,), "PROVIDER_MATCH_ID_REUSED"
        )
        return "identity_conflict"

    def _record_identity_conflict(
        self,
        match: HistoricalMatch,
        snapshot_id: UUID,
        observed_at: datetime,
        existing_fixture_ids: tuple[UUID, ...],
        reason: str,
        context: dict[str, object] | None = None,
    ) -> None:
        facts: dict[str, object] = {
            "provider_competition_id": match.provider_competition_id,
            "home_provider_team_id": match.home_team_id,
            "away_provider_team_id": match.away_team_id,
            "kickoff_at": match.kickoff_at.astimezone(UTC).isoformat(),
            "home_goals": match.home_goals,
            "away_goals": match.away_goals,
            "source_path": match.source_path,
            **(context or {}),
        }
        conflict_sha = sha256_json(
            {
                "provider": self.provider_code,
                "provider_match_id": match.provider_match_id,
                "snapshot_id": str(snapshot_id),
                "existing_fixture_ids": sorted(map(str, existing_fixture_ids)),
                "reason": reason,
                "facts": facts,
            }
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.fixture_identity_ingestion_conflicts (
                    conflict_sha256, provider_code, provider_match_id,
                    source_snapshot_id, existing_fixture_ids, conflict_reason,
                    incoming_facts, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (conflict_sha256) DO NOTHING
                """,
                (
                    conflict_sha,
                    self.provider_code,
                    match.provider_match_id,
                    snapshot_id,
                    list(existing_fixture_ids),
                    reason,
                    json.dumps(facts, sort_keys=True, separators=(",", ":")),
                    observed_at,
                ),
            )

    def _ensure_provider(self) -> UUID:
        proposed = stable_id("provider", self.provider_code)
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.providers (id, code, name, source_type)
                VALUES (%s, %s, %s, %s) ON CONFLICT (code) DO NOTHING
                """,
                (
                    proposed,
                    self.provider_code,
                    self.provider_name,
                    ("git_repository" if self.provider_code == "openfootball" else "file_download"),
                ),
            )
        return self._provider_id()

    def _provider_id(self) -> UUID:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM football.providers WHERE code = %s", (self.provider_code,)
            )
            row = cursor.fetchone()
        if row is None:
            raise ValueError(f"provider is not registered: {self.provider_code}")
        return cast(UUID, row[0])

    def _record_conflict(
        self,
        fixture_id: UUID,
        existing_provider: str,
        existing_home: int,
        existing_away: int,
        existing_snapshot: UUID,
        match: HistoricalMatch,
        snapshot_id: UUID,
    ) -> None:
        conflict_key = sha256_json(
            {
                "fixture_id": str(fixture_id),
                "existing_provider": existing_provider,
                "existing_score": [existing_home, existing_away],
                "incoming_provider": self.provider_code,
                "incoming_score": [match.home_goals, match.away_goals],
                "incoming_snapshot": str(snapshot_id),
            }
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO football.product_source_result_conflicts (
                    canonical_match_id, existing_provider_code, existing_home_goals,
                    existing_away_goals, existing_snapshot_id, incoming_provider_code,
                    incoming_home_goals, incoming_away_goals, incoming_snapshot_id,
                    conflict_key
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (conflict_key) DO NOTHING
                """,
                (
                    fixture_id,
                    existing_provider,
                    existing_home,
                    existing_away,
                    existing_snapshot,
                    self.provider_code,
                    match.home_goals,
                    match.away_goals,
                    snapshot_id,
                    conflict_key,
                ),
            )


def date_only_timestamp(value: datetime) -> datetime:
    """Place unknown kickoff at end of day; eligibility still checks precision explicitly."""
    return datetime.combine(value.date(), time.max, tzinfo=UTC)


def continent_for_country(country: str) -> str:
    normalized = country.casefold()
    if normalized in {"argentina", "brazil", "chile", "mexico"}:
        return "South America" if normalized != "mexico" else "North America"
    if normalized in {"china", "japan", "india"}:
        return "Asia"
    if normalized in {"usa", "united states", "canada"}:
        return "North America"
    if normalized in {"australia", "new zealand"}:
        return "Oceania"
    return "Europe" if country and country != "World" else "World"
