"""Synchronize external club-strength rankings (e.g. StatsUltra) into canonical storage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

import psycopg

from football.identity.countries import club_country_keys, country_keys
from football.identity.names import normalize_team_name
from football.identity.resolver import IdentityResolver
from football.providers.statsultra import (
    STATSULTRA_CLUB_STRENGTH_URL,
    StatsUltraClubRating,
    StatsUltraSnapshot,
    fetch_statsultra_html,
    parse_statsultra_club_strength,
)

_UNRESOLVED_SAMPLE_LIMIT = 25


@dataclass(frozen=True, slots=True)
class ClubStrengthSyncResult:
    provider_code: str
    status: str
    observed_date: date
    source_updated_at: datetime | None
    discovered_club_count: int
    imported_count: int
    updated_count: int
    unchanged_count: int
    resolved_club_count: int
    unresolved_club_count: int
    missing_club_count: int
    raw_payload_sha256: str | None
    error_message: str | None = None
    unresolved_sample: tuple[str, ...] = ()


def sync_statsultra_club_strength(
    conn: psycopg.Connection,
    *,
    html: str | None = None,
    source_url: str = STATSULTRA_CLUB_STRENGTH_URL,
) -> ClubStrengthSyncResult:
    """Fetch, validate, resolve, and persist a complete StatsUltra club-strength snapshot."""
    fallback_date = datetime.now(UTC).date()
    try:
        raw_html = html if html is not None else fetch_statsultra_html(source_url)
        snapshot = parse_statsultra_club_strength(raw_html, fallback_date=fallback_date)
    except Exception as error:
        _record_failed_run(conn, fallback_date, str(error))
        return ClubStrengthSyncResult(
            provider_code="statsultra",
            status="FAILED",
            observed_date=fallback_date,
            source_updated_at=None,
            discovered_club_count=0,
            imported_count=0,
            updated_count=0,
            unchanged_count=0,
            resolved_club_count=0,
            unresolved_club_count=0,
            missing_club_count=0,
            raw_payload_sha256=None,
            error_message=str(error),
        )

    return persist_statsultra_snapshot(conn, snapshot)


def persist_statsultra_snapshot(
    conn: psycopg.Connection, snapshot: StatsUltraSnapshot
) -> ClubStrengthSyncResult:
    """Persist a validated StatsUltraSnapshot transactionally without touching team_elo_history."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('club_strength_sync:statsultra'))")
        previous_sha, previous_updated_at = _latest_succeeded_meta(
            conn, "statsultra", snapshot.observed_date
        )
        previous_keys = _previous_snapshot_keys(conn, "statsultra", snapshot.observed_date)
        current_keys = {club.club_key for club in snapshot.clubs}
        missing_count = len(previous_keys - current_keys) if previous_keys else 0

        same_timestamp = (
            snapshot.source_updated_at is not None
            and previous_updated_at is not None
            and snapshot.source_updated_at == previous_updated_at
        )
        if previous_sha == snapshot.raw_payload_sha256 and (
            snapshot.source_updated_at is None or previous_updated_at is None or same_timestamp
        ):
            resolved_count = _count_existing_resolved(conn, "statsultra", snapshot.observed_date)
            unresolved_keys = _load_existing_unresolved_sample(
                conn, "statsultra", snapshot.observed_date
            )
            total = len(snapshot.clubs)
            result = ClubStrengthSyncResult(
                provider_code="statsultra",
                status="SUCCEEDED",
                observed_date=snapshot.observed_date,
                source_updated_at=snapshot.source_updated_at,
                discovered_club_count=total,
                imported_count=0,
                updated_count=0,
                unchanged_count=total,
                resolved_club_count=resolved_count,
                unresolved_club_count=total - resolved_count,
                missing_club_count=missing_count,
                raw_payload_sha256=snapshot.raw_payload_sha256,
                unresolved_sample=unresolved_keys,
            )
            _insert_sync_run(conn, snapshot, result)
            return result

        team_index = _load_canonical_team_index(conn, "statsultra")
        existing_rows = _load_existing_date_rows(conn, "statsultra", snapshot.observed_date)

        imported = 0
        updated = 0
        unchanged = 0
        resolved = 0
        unresolved_keys: list[str] = []

        for club in snapshot.clubs:
            team_id = resolve_canonical_club_id(club, team_index)
            if team_id is not None:
                resolved += 1
            elif len(unresolved_keys) < _UNRESOLVED_SAMPLE_LIMIT:
                unresolved_keys.append(club.club_key)

            prev = existing_rows.get(club.club_key)
            if prev is None:
                imported += 1
            elif _row_changed(prev, club, team_id):
                updated += 1
            else:
                unchanged += 1

            _upsert_club_strength_row(conn, snapshot, club, team_id)

        total = len(snapshot.clubs)
        result = ClubStrengthSyncResult(
            provider_code="statsultra",
            status="SUCCEEDED",
            observed_date=snapshot.observed_date,
            source_updated_at=snapshot.source_updated_at,
            discovered_club_count=total,
            imported_count=imported,
            updated_count=updated,
            unchanged_count=unchanged,
            resolved_club_count=resolved,
            unresolved_club_count=total - resolved,
            missing_club_count=missing_count,
            raw_payload_sha256=snapshot.raw_payload_sha256,
            unresolved_sample=tuple(unresolved_keys),
        )
        _insert_sync_run(conn, snapshot, result)
        return result


@dataclass(frozen=True, slots=True)
class _CanonicalTeamIndex:
    by_native_id: dict[str, UUID]
    by_name_and_country: dict[tuple[str, str], tuple[UUID, ...]]


def resolve_canonical_club_id(
    club: StatsUltraClubRating, index: _CanonicalTeamIndex
) -> UUID | None:
    """Resolve a club using native mapping first, then normalized name + country corroboration."""
    if club.club_key in index.by_native_id:
        return index.by_native_id[club.club_key]
    norm_name = normalize_team_name(club.club_name)
    if not norm_name:
        return None
    candidates: set[UUID] = set()
    for c_key in country_keys(club.country_name):
        for team_id in index.by_name_and_country.get((norm_name, c_key), ()):
            candidates.add(team_id)
    if len(candidates) == 1:
        return next(iter(candidates))
    return None


def _load_canonical_team_index(
    conn: psycopg.Connection, provider_code: str
) -> _CanonicalTeamIndex:
    resolver = IdentityResolver(conn)
    raw_native: list[tuple[str, UUID]] = []
    for native_id, team_id in conn.execute(
        """
        SELECT tpm.provider_team_id, tpm.team_id
        FROM football.team_provider_mappings tpm
        JOIN football.providers p ON p.id = tpm.provider_id
        WHERE p.code = %s AND tpm.valid_to IS NULL
        """,
        (provider_code,),
    ):
        raw_native.append((str(native_id), team_id))

    club_rows = conn.execute(
        """
        SELECT t.id, pt.name,
               COALESCE(NULLIF(btrim(pt.origin_country), ''), NULLIF(btrim(pt.country), ''))
        FROM football.teams t
        JOIN football.product_teams pt ON pt.team_id = t.id
        WHERE t.entity_kind = 'club'
          AND COALESCE(NULLIF(btrim(pt.origin_country), ''), NULLIF(btrim(pt.country), ''))
              IS NOT NULL
        """
    ).fetchall()

    all_ids: set[UUID] = {team_id for _, team_id in raw_native} | {row[0] for row in club_rows}
    roots = resolver.teams(all_ids) if all_ids else {}

    by_native: dict[str, UUID] = {
        native_id: roots.get(team_id, team_id) for native_id, team_id in raw_native
    }

    root_countries: dict[UUID, set[str]] = {}
    root_primary_names: dict[UUID, set[str]] = {}
    for team_id, name, country in club_rows:
        root_id = roots.get(team_id, team_id)
        for c_key in club_country_keys(str(country)):
            root_countries.setdefault(root_id, set()).add(c_key)
        if norm := normalize_team_name(str(name)):
            root_primary_names.setdefault(root_id, set()).add(norm)

    unique_roots = set(root_countries)
    known_names = resolver.team_names(unique_roots) if unique_roots else {}
    canonical_aliases = resolver.canonical_team_aliases(unique_roots) if unique_roots else {}

    by_name_country: dict[tuple[str, str], set[UUID]] = {}
    for root_id, c_keys in root_countries.items():
        forms = (
            set(root_primary_names.get(root_id, ()))
            | set(known_names.get(root_id, ()))
            | set(canonical_aliases.get(root_id, ()))
        )
        for form in forms:
            for c_key in c_keys:
                by_name_country.setdefault((form, c_key), set()).add(root_id)

    return _CanonicalTeamIndex(
        by_native_id=by_native,
        by_name_and_country={k: tuple(sorted(v, key=str)) for k, v in by_name_country.items()},
    )


def _latest_succeeded_meta(
    conn: psycopg.Connection, provider_code: str, observed_date: date
) -> tuple[str | None, datetime | None]:
    row = conn.execute(
        """
        SELECT raw_payload_sha256, source_updated_at
        FROM football.club_strength_sync_runs
        WHERE provider_code = %s AND observed_date = %s AND status = 'SUCCEEDED'
        ORDER BY started_at DESC
        LIMIT 1
        """,
        (provider_code, observed_date),
    ).fetchone()
    if not row:
        return None, None
    return (str(row[0]) if row[0] is not None else None), row[1]


def _load_existing_unresolved_sample(
    conn: psycopg.Connection, provider_code: str, observed_date: date
) -> tuple[str, ...]:
    rows = conn.execute(
        """
        SELECT provider_club_key
        FROM football.club_strength_observations
        WHERE provider_code = %s AND observed_date = %s AND canonical_team_id IS NULL
        ORDER BY global_rank ASC
        LIMIT %s
        """,
        (provider_code, observed_date, _UNRESOLVED_SAMPLE_LIMIT),
    ).fetchall()
    return tuple(str(r[0]) for r in rows)


def _previous_snapshot_keys(
    conn: psycopg.Connection, provider_code: str, observed_date: date
) -> set[str]:
    prev_date_row = conn.execute(
        """
        SELECT MAX(observed_date)
        FROM football.club_strength_observations
        WHERE provider_code = %s AND observed_date < %s
        """,
        (provider_code, observed_date),
    ).fetchone()
    if not prev_date_row or prev_date_row[0] is None:
        return set()
    rows = conn.execute(
        """
        SELECT provider_club_key
        FROM football.club_strength_observations
        WHERE provider_code = %s AND observed_date = %s
        """,
        (provider_code, prev_date_row[0]),
    ).fetchall()
    return {str(r[0]) for r in rows}


def _count_existing_resolved(
    conn: psycopg.Connection, provider_code: str, observed_date: date
) -> int:
    row = conn.execute(
        """
        SELECT count(*)
        FROM football.club_strength_observations
        WHERE provider_code = %s AND observed_date = %s AND canonical_team_id IS NOT NULL
        """,
        (provider_code, observed_date),
    ).fetchone()
    return int(row[0]) if row else 0


def _load_existing_date_rows(
    conn: psycopg.Connection, provider_code: str, observed_date: date
) -> dict[str, tuple[float, float | None, float | None, int, UUID | None]]:
    rows = conn.execute(
        """
        SELECT provider_club_key, overall_rating, attack_rating, defence_rating,
               global_rank, canonical_team_id
        FROM football.club_strength_observations
        WHERE provider_code = %s AND observed_date = %s
        """,
        (provider_code, observed_date),
    ).fetchall()
    return {
        str(r[0]): (float(r[1]), r[2], r[3], int(r[4]), r[5])
        for r in rows
    }


def _row_changed(
    prev: tuple[float, float | None, float | None, int, UUID | None],
    club: StatsUltraClubRating,
    team_id: UUID | None,
) -> bool:
    return (
        prev[0] != club.overall_rating
        or prev[1] != club.attack_rating
        or prev[2] != club.defence_rating
        or prev[3] != club.global_rank
        or prev[4] != team_id
    )


def _upsert_club_strength_row(
    conn: psycopg.Connection,
    snapshot: StatsUltraSnapshot,
    club: StatsUltraClubRating,
    team_id: UUID | None,
) -> None:
    conn.execute(
        """
        INSERT INTO football.club_strength_observations (
            provider_code, observed_date, source_updated_at,
            provider_club_key, club_name, club_abbreviation,
            league_name, country_name, country_code, canonical_team_id,
            overall_rating, attack_rating, defence_rating,
            global_rank, attack_rank, defence_rank, league_rank, league_size,
            rank_7d_delta, rating_7d_delta, rating_90d_delta,
            trend_series, source_url, raw_payload_sha256
        ) VALUES (
            'statsultra', %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s,
            %s::jsonb, %s, %s
        )
        ON CONFLICT (provider_code, observed_date, provider_club_key) DO UPDATE SET
            source_updated_at = EXCLUDED.source_updated_at,
            ingested_at = clock_timestamp(),
            club_name = EXCLUDED.club_name,
            club_abbreviation = EXCLUDED.club_abbreviation,
            league_name = EXCLUDED.league_name,
            country_name = EXCLUDED.country_name,
            country_code = EXCLUDED.country_code,
            canonical_team_id = COALESCE(
                EXCLUDED.canonical_team_id,
                football.club_strength_observations.canonical_team_id
            ),
            overall_rating = EXCLUDED.overall_rating,
            attack_rating = EXCLUDED.attack_rating,
            defence_rating = EXCLUDED.defence_rating,
            global_rank = EXCLUDED.global_rank,
            attack_rank = EXCLUDED.attack_rank,
            defence_rank = EXCLUDED.defence_rank,
            league_rank = EXCLUDED.league_rank,
            league_size = EXCLUDED.league_size,
            rank_7d_delta = EXCLUDED.rank_7d_delta,
            rating_7d_delta = EXCLUDED.rating_7d_delta,
            rating_90d_delta = EXCLUDED.rating_90d_delta,
            trend_series = EXCLUDED.trend_series,
            source_url = EXCLUDED.source_url,
            raw_payload_sha256 = EXCLUDED.raw_payload_sha256
        """,
        (
            snapshot.observed_date,
            snapshot.source_updated_at,
            club.club_key,
            club.club_name,
            club.abbreviation,
            club.league_name,
            club.country_name,
            club.country_code,
            team_id,
            club.overall_rating,
            club.attack_rating,
            club.defence_rating,
            club.global_rank,
            club.attack_rank,
            club.defence_rank,
            club.league_rank,
            club.league_size,
            club.rank_7d_delta,
            club.rating_7d_delta,
            club.rating_90d_delta,
            json.dumps(list(club.trend_series)),
            club.club_url,
            snapshot.raw_payload_sha256,
        ),
    )


def _insert_sync_run(
    conn: psycopg.Connection,
    snapshot: StatsUltraSnapshot,
    result: ClubStrengthSyncResult,
) -> None:
    conn.execute(
        """
        INSERT INTO football.club_strength_sync_runs (
            provider_code, status, observed_date, source_updated_at,
            expected_club_count, discovered_club_count,
            imported_count, updated_count, unchanged_count,
            resolved_club_count, unresolved_club_count, missing_club_count,
            raw_payload_sha256, finished_at
        ) VALUES (
            %s, %s, %s, %s,
            %s, %s,
            %s, %s, %s,
            %s, %s, %s,
            %s, clock_timestamp()
        )
        """,
        (
            result.provider_code,
            result.status,
            result.observed_date,
            result.source_updated_at,
            snapshot.expected_club_count,
            result.discovered_club_count,
            result.imported_count,
            result.updated_count,
            result.unchanged_count,
            result.resolved_club_count,
            result.unresolved_club_count,
            result.missing_club_count,
            result.raw_payload_sha256,
        ),
    )


def _record_failed_run(
    conn: psycopg.Connection, observed_date: date, error_message: str
) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO football.club_strength_sync_runs (
                provider_code, status, observed_date, error_message, finished_at
            ) VALUES ('statsultra', 'FAILED', %s, %s, clock_timestamp())
            """,
            (observed_date, error_message[:1000]),
        )
