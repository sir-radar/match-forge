"""Synchronize Opta Power Rankings into physically separate men/women club & league tables."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from uuid import UUID

import psycopg

from football.identity.countries import club_country_keys, country_keys
from football.identity.names import normalize_team_name, team_category
from football.identity.resolver import IdentityResolver
from football.providers.opta_power_rankings import (
    OPTA_PROVIDER_CODE,
    FreshnessStatus,
    OptaClubRating,
    OptaClubSnapshot,
    OptaDatasetScope,
    OptaGender,
    OptaLeagueSnapshot,
    OptaPowerRankingsConfig,
    PublicOptaBundle,
    derive_league_ratings_from_clubs,
    evaluate_snapshot_freshness,
    fetch_opta_json_payload,
    fetch_public_opta_clubs_bundle,
    parse_opta_club_rankings,
    parse_opta_league_rankings,
)

MappingStatus = Literal["MATCHED", "UNMATCHED", "AMBIGUOUS"]

_CLUB_TABLE: dict[OptaGender, str] = {
    "MEN": "football.opta_men_club_rankings",
    "WOMEN": "football.opta_women_club_rankings",
}
_LEAGUE_TABLE: dict[OptaGender, str] = {
    "MEN": "football.opta_men_league_rankings",
    "WOMEN": "football.opta_women_league_rankings",
}


@dataclass(frozen=True, slots=True)
class OptaDatasetSyncResult:
    dataset_scope: OptaDatasetScope
    gender: OptaGender
    status: str
    freshness_status: FreshnessStatus
    observed_date: date
    source_published_date: date | None
    source_updated_at: datetime | None
    source_url: str | None
    retrieved_count: int
    parsed_count: int
    accepted_count: int
    rejected_count: int
    imported_count: int
    updated_count: int
    unchanged_count: int
    matched_count: int
    unmatched_count: int
    ambiguous_count: int
    missing_count: int
    rating_source: str | None = None
    raw_payload_sha256: str | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class OptaFullSyncResult:
    provider_code: str
    scheduled_for: datetime
    datasets: tuple[OptaDatasetSyncResult, ...]

    @property
    def overall_status(self) -> str:
        statuses = {d.status for d in self.datasets}
        if statuses == {"SUCCEEDED"}:
            return "SUCCEEDED"
        if "SUCCEEDED" in statuses or "PARTIAL" in statuses:
            return "PARTIAL"
        return "FAILED"


@dataclass(frozen=True, slots=True)
class _GenderedTeamIndex:
    by_native_id: dict[str, UUID]
    team_genders: dict[UUID, str]
    by_gender_name_country: dict[tuple[str, str, str], tuple[UUID, ...]]


@dataclass(frozen=True, slots=True)
class _GenderedCompetitionIndex:
    by_native_id: dict[str, UUID]
    comp_genders: dict[UUID, str]
    by_gender_name_country: dict[tuple[str, str, str], tuple[UUID, ...]]
    by_gender_name: dict[tuple[str, str], tuple[UUID, ...]]


def sync_opta_power_rankings(
    conn: psycopg.Connection,
    *,
    config: OptaPowerRankingsConfig | None = None,
    scheduled_for: datetime | None = None,
    men_clubs_payload: object | None = None,
    women_clubs_payload: object | None = None,
    men_leagues_payload: object | None = None,
    women_leagues_payload: object | None = None,
    derive_missing_leagues: bool = True,
) -> OptaFullSyncResult:
    """Fetch, parse, validate, resolve, and persist all 4 Opta datasets independently."""
    cfg = config or OptaPowerRankingsConfig.from_env()
    now_utc = datetime.now(UTC)
    sched = (scheduled_for or now_utc).astimezone(UTC)
    expected_date = sched.date()

    bundle: PublicOptaBundle | None = None
    if (men_clubs_payload is None or women_clubs_payload is None) and cfg.index_js_url:
        try:
            bundle = fetch_public_opta_clubs_bundle(cfg)
        except Exception:
            bundle = None

    results: list[OptaDatasetSyncResult] = []
    club_snapshots: dict[OptaGender, OptaClubSnapshot] = {}

    for scope, gender, injected, bundle_arr in (
        ("MEN_CLUBS", "MEN", men_clubs_payload, bundle.men_clubs if bundle else None),
        ("WOMEN_CLUBS", "WOMEN", women_clubs_payload, bundle.women_clubs if bundle else None),
    ):
        res, snap = _sync_club_dataset(
            conn,
            config=cfg,
            scope=scope,  # type: ignore[arg-type]
            gender=gender,  # type: ignore[arg-type]
            scheduled_for=sched,
            expected_date=expected_date,
            now_utc=now_utc,
            injected_payload=injected,
            bundle_payload=bundle_arr,
            bundle_meta=bundle,
        )
        results.append(res)
        if snap is not None:
            club_snapshots[gender] = snap  # type: ignore[index]

    for scope, gender, injected in (
        ("MEN_LEAGUES", "MEN", men_leagues_payload),
        ("WOMEN_LEAGUES", "WOMEN", women_leagues_payload),
    ):
        res = _sync_league_dataset(
            conn,
            config=cfg,
            scope=scope,  # type: ignore[arg-type]
            gender=gender,  # type: ignore[arg-type]
            scheduled_for=sched,
            expected_date=expected_date,
            now_utc=now_utc,
            injected_payload=injected,
            fallback_club_snapshot=club_snapshots.get(gender) if derive_missing_leagues else None,  # type: ignore[arg-type]
        )
        results.append(res)

    return OptaFullSyncResult(
        provider_code=OPTA_PROVIDER_CODE,
        scheduled_for=sched,
        datasets=tuple(results),
    )


def _sync_club_dataset(
    conn: psycopg.Connection,
    *,
    config: OptaPowerRankingsConfig,
    scope: OptaDatasetScope,
    gender: OptaGender,
    scheduled_for: datetime,
    expected_date: date,
    now_utc: datetime,
    injected_payload: object | None,
    bundle_payload: list[dict[str, object]] | None,
    bundle_meta: PublicOptaBundle | None,
) -> tuple[OptaDatasetSyncResult, OptaClubSnapshot | None]:
    src_url: str | None = None
    try:
        if injected_payload is not None:
            snapshot = parse_opta_club_rankings(
                injected_payload, gender=gender, fallback_date=expected_date
            )
        elif bundle_payload is not None and bundle_meta is not None:
            src_url = bundle_meta.source_url
            snapshot = parse_opta_club_rankings(
                bundle_payload,
                gender=gender,
                fallback_date=expected_date,
                source_published_date=bundle_meta.source_published_date,
                source_updated_at=bundle_meta.source_updated_at,
                source_url=src_url,
            )
        else:
            raw_payload, last_mod, src_url = fetch_opta_json_payload(
                config.url_for_scope(scope), config
            )
            snapshot = parse_opta_club_rankings(
                raw_payload,
                gender=gender,
                fallback_date=expected_date,
                source_updated_at=last_mod,
                source_url=src_url,
            )
    except Exception as err:
        _record_failed_opta_run(
            conn,
            scope=scope,
            gender=gender,
            scheduled_for=scheduled_for,
            observed_date=expected_date,
            source_url=src_url or config.url_for_scope(scope),
            error_message=str(err),
        )
        return (
            OptaDatasetSyncResult(
                dataset_scope=scope,
                gender=gender,
                status="FAILED",
                freshness_status="UNKNOWN",
                observed_date=expected_date,
                source_published_date=None,
                source_updated_at=None,
                source_url=src_url or config.url_for_scope(scope),
                retrieved_count=0,
                parsed_count=0,
                accepted_count=0,
                rejected_count=0,
                imported_count=0,
                updated_count=0,
                unchanged_count=0,
                matched_count=0,
                unmatched_count=0,
                ambiguous_count=0,
                missing_count=0,
                error_message=str(err),
            ),
            None,
        )

    freshness = evaluate_snapshot_freshness(
        expected_date=expected_date,
        source_published_date=snapshot.source_published_date,
        source_updated_at=snapshot.source_updated_at,
        now_utc=now_utc,
    )
    res = persist_opta_club_snapshot(
        conn,
        snapshot,
        scope=scope,
        scheduled_for=scheduled_for,
        freshness_status=freshness,
    )
    return res, snapshot


def persist_opta_club_snapshot(
    conn: psycopg.Connection,
    snapshot: OptaClubSnapshot,
    *,
    scope: OptaDatasetScope,
    scheduled_for: datetime,
    freshness_status: FreshnessStatus,
) -> OptaDatasetSyncResult:
    """Persist an Opta club snapshot into its gender-dedicated table with batch upserts."""
    table = _CLUB_TABLE[snapshot.gender]
    with conn.transaction():
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (f"opta_power_rankings:{scope}",),
        )
        prev_sha, prev_updated = _latest_succeeded_scope_meta(
            conn, scope, snapshot.observed_date
        )
        prev_keys = _previous_club_keys(conn, table, snapshot.observed_date)
        current_keys = {club.contestant_id for club in snapshot.clubs}
        missing_count = len(prev_keys - current_keys) if prev_keys else 0

        same_ts = (
            snapshot.source_updated_at is not None
            and prev_updated is not None
            and snapshot.source_updated_at == prev_updated
        )
        if prev_sha == snapshot.raw_payload_sha256 and (
            snapshot.source_updated_at is None or prev_updated is None or same_ts
        ):
            counts = _count_existing_mappings(conn, table, snapshot.observed_date)
            result = OptaDatasetSyncResult(
                dataset_scope=scope,
                gender=snapshot.gender,
                status="SUCCEEDED",
                freshness_status=freshness_status,
                observed_date=snapshot.observed_date,
                source_published_date=snapshot.source_published_date,
                source_updated_at=snapshot.source_updated_at,
                source_url=snapshot.source_url,
                retrieved_count=snapshot.retrieved_count,
                parsed_count=snapshot.parsed_count,
                accepted_count=snapshot.accepted_count,
                rejected_count=snapshot.rejected_count,
                imported_count=0,
                updated_count=0,
                unchanged_count=snapshot.accepted_count,
                matched_count=counts["MATCHED"],
                unmatched_count=counts["UNMATCHED"],
                ambiguous_count=counts["AMBIGUOUS"],
                missing_count=missing_count,
                raw_payload_sha256=snapshot.raw_payload_sha256,
            )
            _insert_opta_sync_run(conn, result, scheduled_for=scheduled_for)
            return result

        team_index = _load_gendered_team_index(conn, OPTA_PROVIDER_CODE)
        comp_index = _load_gendered_competition_index(conn, OPTA_PROVIDER_CODE)
        existing_rows = _load_existing_club_rows(conn, table, snapshot.observed_date)

        imported = 0
        updated = 0
        unchanged = 0
        matched = 0
        unmatched = 0
        ambiguous = 0
        upsert_params: list[tuple[object, ...]] = []

        for club in snapshot.clubs:
            team_id, mapping_status = resolve_opta_club_identity(club, team_index)
            comp_id, _ = _resolve_competition_by_name(
                club.league_id,
                club.league_name or "",
                club.country_name,
                club.gender,
                comp_index,
            )
            if mapping_status == "MATCHED":
                matched += 1
            elif mapping_status == "AMBIGUOUS":
                ambiguous += 1
            else:
                unmatched += 1

            prev = existing_rows.get(club.contestant_id)
            if prev is None:
                imported += 1
            elif (
                prev[0] != club.current_rating
                or prev[1] != club.global_rank
                or prev[2] != team_id
                or prev[3] != mapping_status
            ):
                updated += 1
            else:
                unchanged += 1

            upsert_params.append(
                (
                    snapshot.observed_date,
                    snapshot.source_published_date,
                    snapshot.source_updated_at,
                    club.contestant_id,
                    club.opta_id,
                    club.club_name,
                    club.short_name,
                    club.full_club_name,
                    club.club_code,
                    club.country_id,
                    club.country_name,
                    club.confederation_id,
                    club.confederation_name,
                    club.league_id,
                    club.league_name,
                    team_id,
                    comp_id,
                    mapping_status,
                    club.global_rank,
                    club.confederation_rank,
                    club.league_global_rank,
                    club.league_confederation_rank,
                    club.current_rating,
                    club.highest_season_rating,
                    club.lowest_season_rating,
                    club.season_average_rating,
                    club.last_week_rating,
                    club.last_week_global_rank,
                    club.last_week_confederation_rank,
                    club.rank_7d_delta,
                    club.rating_7d_delta,
                    json.dumps(list(club.tournaments)),
                    club.source_url,
                    snapshot.raw_payload_sha256,
                )
            )

        _batch_upsert_clubs(conn, table, upsert_params)

        result = OptaDatasetSyncResult(
            dataset_scope=scope,
            gender=snapshot.gender,
            status="SUCCEEDED",
            freshness_status=freshness_status,
            observed_date=snapshot.observed_date,
            source_published_date=snapshot.source_published_date,
            source_updated_at=snapshot.source_updated_at,
            source_url=snapshot.source_url,
            retrieved_count=snapshot.retrieved_count,
            parsed_count=snapshot.parsed_count,
            accepted_count=snapshot.accepted_count,
            rejected_count=snapshot.rejected_count,
            imported_count=imported,
            updated_count=updated,
            unchanged_count=unchanged,
            matched_count=matched,
            unmatched_count=unmatched,
            ambiguous_count=ambiguous,
            missing_count=missing_count,
            raw_payload_sha256=snapshot.raw_payload_sha256,
        )
        _insert_opta_sync_run(conn, result, scheduled_for=scheduled_for)
        return result


def _sync_league_dataset(
    conn: psycopg.Connection,
    *,
    config: OptaPowerRankingsConfig,
    scope: OptaDatasetScope,
    gender: OptaGender,
    scheduled_for: datetime,
    expected_date: date,
    now_utc: datetime,
    injected_payload: object | None,
    fallback_club_snapshot: OptaClubSnapshot | None,
) -> OptaDatasetSyncResult:
    src_url = config.url_for_scope(scope)
    try:
        if injected_payload is not None:
            snapshot = parse_opta_league_rankings(
                injected_payload, gender=gender, fallback_date=expected_date
            )
        else:
            try:
                raw, last_mod, src_url = fetch_opta_json_payload(src_url, config)
                snapshot = parse_opta_league_rankings(
                    raw,
                    gender=gender,
                    fallback_date=expected_date,
                    source_updated_at=last_mod,
                    source_url=src_url,
                )
            except Exception:
                if fallback_club_snapshot is None:
                    raise
                snapshot = derive_league_ratings_from_clubs(fallback_club_snapshot)
    except Exception as err:
        _record_failed_opta_run(
            conn,
            scope=scope,
            gender=gender,
            scheduled_for=scheduled_for,
            observed_date=expected_date,
            source_url=src_url,
            error_message=str(err),
        )
        return OptaDatasetSyncResult(
            dataset_scope=scope,
            gender=gender,
            status="FAILED",
            freshness_status="UNKNOWN",
            observed_date=expected_date,
            source_published_date=None,
            source_updated_at=None,
            source_url=src_url,
            retrieved_count=0,
            parsed_count=0,
            accepted_count=0,
            rejected_count=0,
            imported_count=0,
            updated_count=0,
            unchanged_count=0,
            matched_count=0,
            unmatched_count=0,
            ambiguous_count=0,
            missing_count=0,
            error_message=str(err),
        )

    freshness = evaluate_snapshot_freshness(
        expected_date=expected_date,
        source_published_date=snapshot.source_published_date,
        source_updated_at=snapshot.source_updated_at,
        now_utc=now_utc,
    )
    return persist_opta_league_snapshot(
        conn,
        snapshot,
        scope=scope,
        scheduled_for=scheduled_for,
        freshness_status=freshness,
    )


def persist_opta_league_snapshot(
    conn: psycopg.Connection,
    snapshot: OptaLeagueSnapshot,
    *,
    scope: OptaDatasetScope,
    scheduled_for: datetime,
    freshness_status: FreshnessStatus,
) -> OptaDatasetSyncResult:
    """Persist an Opta league snapshot into its gender-dedicated table with batch upserts."""
    table = _LEAGUE_TABLE[snapshot.gender]
    with conn.transaction():
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (f"opta_power_rankings:{scope}",),
        )
        comp_index = _load_gendered_competition_index(conn, OPTA_PROVIDER_CODE)
        existing = _load_existing_league_rows(
            conn, table, snapshot.observed_date, snapshot.rating_source
        )

        imported = 0
        updated = 0
        unchanged = 0
        matched = 0
        unmatched = 0
        ambiguous = 0
        upsert_params: list[tuple[object, ...]] = []

        for league in snapshot.leagues:
            comp_id, mapping_status = _resolve_competition_by_name(
                league.league_id,
                league.league_name,
                league.country_name,
                league.gender,
                comp_index,
            )
            if mapping_status == "MATCHED":
                matched += 1
            elif mapping_status == "AMBIGUOUS":
                ambiguous += 1
            else:
                unmatched += 1

            prev = existing.get(league.league_id)
            if prev is None:
                imported += 1
            elif (
                prev[0] != league.season_average_rating
                or prev[1] != league.global_rank
                or prev[2] != comp_id
                or prev[3] != mapping_status
            ):
                updated += 1
            else:
                unchanged += 1

            upsert_params.append(
                (
                    snapshot.observed_date,
                    snapshot.source_published_date,
                    snapshot.source_updated_at,
                    league.league_id,
                    league.league_name,
                    league.country_id,
                    league.country_name,
                    league.confederation_id,
                    league.confederation_name,
                    comp_id,
                    mapping_status,
                    league.league_size,
                    league.global_rank,
                    league.last_week_global_rank,
                    league.confederation_rank,
                    league.last_week_confederation_rank,
                    league.season_average_rating,
                    league.last_week_season_average_rating,
                    league.top_10_rating,
                    league.top_5_rating,
                    league.rank_7d_delta,
                    league.rating_7d_delta,
                    league.rating_source,
                    league.derivation_method,
                    league.completeness_ratio,
                    league.source_url,
                    snapshot.raw_payload_sha256,
                )
            )

        _batch_upsert_leagues(conn, table, upsert_params)

        result = OptaDatasetSyncResult(
            dataset_scope=scope,
            gender=snapshot.gender,
            status="SUCCEEDED",
            freshness_status=freshness_status,
            observed_date=snapshot.observed_date,
            source_published_date=snapshot.source_published_date,
            source_updated_at=snapshot.source_updated_at,
            source_url=snapshot.source_url,
            retrieved_count=snapshot.retrieved_count,
            parsed_count=snapshot.parsed_count,
            accepted_count=snapshot.accepted_count,
            rejected_count=snapshot.rejected_count,
            imported_count=imported,
            updated_count=updated,
            unchanged_count=unchanged,
            matched_count=matched,
            unmatched_count=unmatched,
            ambiguous_count=ambiguous,
            missing_count=0,
            rating_source=snapshot.rating_source,
            raw_payload_sha256=snapshot.raw_payload_sha256,
        )
        _insert_opta_sync_run(conn, result, scheduled_for=scheduled_for)
        return result


def resolve_opta_club_identity(
    club: OptaClubRating, index: _GenderedTeamIndex
) -> tuple[UUID | None, MappingStatus]:
    """Resolve an Opta club strictly within its gender cohort; quarantine conflicts."""
    for key in (club.contestant_id, str(club.opta_id) if club.opta_id is not None else ""):
        if key and key in index.by_native_id:
            mapped_id = index.by_native_id[key]
            known_gender = index.team_genders.get(mapped_id, "UNKNOWN")
            if known_gender not in ("UNKNOWN", club.gender):
                return None, "AMBIGUOUS"
            return mapped_id, "MATCHED"

    if not club.country_name:
        return None, "UNMATCHED"
    c_keys = country_keys(club.country_name)
    return _resolve_club_by_names(club, c_keys, index)


def _resolve_club_by_names(
    club: OptaClubRating, c_keys: tuple[str, ...], index: _GenderedTeamIndex
) -> tuple[UUID | None, MappingStatus]:
    for raw_name in (club.club_name, club.full_club_name, club.short_name):
        if not raw_name:
            continue
        norm_name = normalize_team_name(raw_name)
        if not norm_name:
            continue
        candidates = {
            tid
            for c_key in c_keys
            for tid in index.by_gender_name_country.get((club.gender, norm_name, c_key), ())
        }
        if len(candidates) == 1:
            return next(iter(candidates)), "MATCHED"
        if len(candidates) > 1:
            return None, "AMBIGUOUS"
    return None, "UNMATCHED"


def _resolve_competition_by_name(
    league_id: str | None,
    comp_name: str,
    country_name: str | None,
    gender: OptaGender,
    index: _GenderedCompetitionIndex,
) -> tuple[UUID | None, MappingStatus]:
    if league_id and league_id in index.by_native_id:
        mapped_id = index.by_native_id[league_id]
        known_gender = index.comp_genders.get(mapped_id, "UNKNOWN")
        if known_gender not in ("UNKNOWN", gender):
            return None, "AMBIGUOUS"
        return mapped_id, "MATCHED"

    norm = comp_name.strip().casefold()
    if not norm:
        return None, "UNMATCHED"

    candidates: set[UUID] = set()
    if country_name:
        for c_key in country_keys(country_name):
            candidates.update(index.by_gender_name_country.get((gender, norm, c_key), ()))
    if not candidates:
        candidates.update(index.by_gender_name.get((gender, norm), ()))

    if len(candidates) == 1:
        return next(iter(candidates)), "MATCHED"
    if len(candidates) > 1:
        return None, "AMBIGUOUS"
    return None, "UNMATCHED"


def _classify_team_gender(name: str, observed_genders: set[str]) -> str:
    upper = {g.strip().upper() for g in observed_genders if g and g.strip()}
    if "WOMEN" in upper or "FEMALE" in upper:
        return "WOMEN"
    if "women" in team_category(name):
        return "WOMEN"
    if "MEN" in upper or "MALE" in upper:
        return "MEN"
    return "MEN"


def _load_gendered_team_index(
    conn: psycopg.Connection, provider_code: str
) -> _GenderedTeamIndex:
    resolver = IdentityResolver(conn)
    raw_native = [
        (str(nid), tid)
        for nid, tid in conn.execute(
            """
            SELECT tpm.provider_team_id, tpm.team_id
            FROM football.team_provider_mappings tpm
            JOIN football.providers p ON p.id = tpm.provider_id
            WHERE p.code = %s AND tpm.valid_to IS NULL
            """,
            (provider_code,),
        ).fetchall()
    ]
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
    gender_rows = conn.execute(
        """
        SELECT team_id, gender
        FROM football.team_observations
        WHERE gender IS NOT NULL AND btrim(gender) <> ''
        """
    ).fetchall()

    all_ids = {tid for _, tid in raw_native} | {r[0] for r in club_rows}
    roots = resolver.teams(all_ids) if all_ids else {}

    obs_genders: dict[UUID, set[str]] = {}
    for tid, g in gender_rows:
        obs_genders.setdefault(roots.get(tid, tid), set()).add(str(g))

    by_native = {nid: roots.get(tid, tid) for nid, tid in raw_native}
    root_countries: dict[UUID, set[str]] = {}
    root_primary_names: dict[UUID, set[str]] = {}
    team_genders: dict[UUID, str] = {}

    for tid, name, country in club_rows:
        root_id = roots.get(tid, tid)
        for c_key in club_country_keys(str(country)):
            root_countries.setdefault(root_id, set()).add(c_key)
        if norm := normalize_team_name(str(name)):
            root_primary_names.setdefault(root_id, set()).add(norm)
        team_genders[root_id] = _classify_team_gender(
            str(name), obs_genders.get(root_id, set())
        )

    unique_roots = set(root_countries)
    known_names = resolver.team_names(unique_roots) if unique_roots else {}
    canonical_aliases = resolver.canonical_team_aliases(unique_roots) if unique_roots else {}

    by_gnc: dict[tuple[str, str, str], set[UUID]] = {}
    for root_id, c_keys in root_countries.items():
        g_bucket = team_genders.get(root_id, "MEN")
        forms = (
            set(root_primary_names.get(root_id, ()))
            | set(known_names.get(root_id, ()))
            | set(canonical_aliases.get(root_id, ()))
        )
        for form in forms:
            for c_key in c_keys:
                by_gnc.setdefault((g_bucket, form, c_key), set()).add(root_id)

    return _GenderedTeamIndex(
        by_native_id=by_native,
        team_genders=team_genders,
        by_gender_name_country={k: tuple(sorted(v, key=str)) for k, v in by_gnc.items()},
    )


def _load_gendered_competition_index(
    conn: psycopg.Connection, provider_code: str
) -> _GenderedCompetitionIndex:
    by_native: dict[str, UUID] = {}
    for nid, cid in conn.execute(
        """
        SELECT cpm.provider_competition_id, cpm.competition_id
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        WHERE p.code = %s AND cpm.valid_to IS NULL
        """,
        (provider_code,),
    ).fetchall():
        by_native[str(nid)] = cid

    comp_genders: dict[UUID, str] = {}
    for cid, g in conn.execute(
        """
        SELECT competition_id, gender
        FROM football.competition_observations
        WHERE gender IS NOT NULL AND btrim(gender) <> ''
        """
    ).fetchall():
        upper = str(g).strip().upper()
        if "WOMEN" in upper or "FEMALE" in upper:
            comp_genders[cid] = "WOMEN"
        elif cid not in comp_genders:
            comp_genders[cid] = "MEN"

    by_gnc: dict[tuple[str, str, str], set[UUID]] = {}
    by_gn: dict[tuple[str, str], set[UUID]] = {}
    for cid, name, country in conn.execute(
        """
        SELECT competition_id, name, country
        FROM football.product_competitions
        WHERE name IS NOT NULL AND btrim(name) <> ''
        """
    ).fetchall():
        cname = str(name).strip()
        g_bucket = comp_genders.get(cid)
        if g_bucket is None:
            g_bucket = "WOMEN" if "women" in team_category(cname) else "MEN"
            comp_genders[cid] = g_bucket
        norm = cname.casefold()
        by_gn.setdefault((g_bucket, norm), set()).add(cid)
        if country:
            for c_key in country_keys(str(country)):
                by_gnc.setdefault((g_bucket, norm, c_key), set()).add(cid)

    return _GenderedCompetitionIndex(
        by_native_id=by_native,
        comp_genders=comp_genders,
        by_gender_name_country={k: tuple(sorted(v, key=str)) for k, v in by_gnc.items()},
        by_gender_name={k: tuple(sorted(v, key=str)) for k, v in by_gn.items()},
    )


def build_opta_coverage_report(conn: psycopg.Connection) -> dict[str, object]:
    """Summarize actual Opta data, distributions, confederations, and mapping across tables."""
    datasets: dict[str, object] = {}
    for label, table, key_col, rating_col in (
        ("men_clubs", "football.opta_men_club_rankings", "contestant_id", "current_rating"),
        ("women_clubs", "football.opta_women_club_rankings", "contestant_id", "current_rating"),
        ("men_leagues", "football.opta_men_league_rankings", "league_id", "season_average_rating"),
        (
            "women_leagues",
            "football.opta_women_league_rankings",
            "league_id",
            "season_average_rating",
        ),
    ):
        summary = conn.execute(
            f"""
            SELECT count(*),
                   count(DISTINCT {key_col}),
                   count(DISTINCT observed_date),
                   count(DISTINCT country_name) FILTER (WHERE country_name IS NOT NULL),
                   count(DISTINCT confederation_name) FILTER (
                       WHERE confederation_name IS NOT NULL
                   ),
                   count(*) FILTER (WHERE mapping_status = 'MATCHED'),
                   count(*) FILTER (WHERE mapping_status = 'UNMATCHED'),
                   count(*) FILTER (WHERE mapping_status = 'AMBIGUOUS'),
                   MIN({rating_col}),
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {rating_col}),
                   AVG({rating_col}),
                   MAX({rating_col}),
                   MIN(observed_date),
                   MAX(observed_date)
            FROM {table}
            """
        ).fetchone()
        conf_rows = conn.execute(
            f"""
            SELECT COALESCE(confederation_name, 'Unknown'), count(*)
            FROM {table}
            GROUP BY COALESCE(confederation_name, 'Unknown')
            ORDER BY count(*) DESC
            """
        ).fetchall()
        datasets[label] = {
            "total_rows": int(summary[0]),
            "unique_entities": int(summary[1]),
            "snapshot_dates": int(summary[2]),
            "unique_countries": int(summary[3]),
            "unique_confederations": int(summary[4]),
            "matched": int(summary[5]),
            "unmatched": int(summary[6]),
            "ambiguous": int(summary[7]),
            "rating_min": round(float(summary[8]), 4) if summary[8] is not None else None,
            "rating_median": round(float(summary[9]), 4) if summary[9] is not None else None,
            "rating_mean": round(float(summary[10]), 4) if summary[10] is not None else None,
            "rating_max": round(float(summary[11]), 4) if summary[11] is not None else None,
            "earliest_observed_date": summary[12].isoformat() if summary[12] else None,
            "latest_observed_date": summary[13].isoformat() if summary[13] else None,
            "by_confederation": {str(r[0]): int(r[1]) for r in conf_rows},
        }

    sync_rows = conn.execute(
        """
        SELECT DISTINCT ON (dataset_scope)
               dataset_scope, gender, status, freshness_status, observed_date,
               source_published_date, source_updated_at, source_url,
               retrieved_count, parsed_count, accepted_count, rejected_count,
               imported_count, updated_count, unchanged_count,
               matched_count, unmatched_count, ambiguous_count,
               rating_source, finished_at, error_message
        FROM football.opta_power_rankings_sync_runs
        ORDER BY dataset_scope, started_at DESC
        """
    ).fetchall()

    return {
        "provider_code": OPTA_PROVIDER_CODE,
        "datasets": datasets,
        "latest_sync_by_scope": [
            {
                "dataset_scope": r[0],
                "gender": r[1],
                "status": r[2],
                "freshness_status": r[3],
                "observed_date": r[4].isoformat() if r[4] else None,
                "source_published_date": r[5].isoformat() if r[5] else None,
                "source_updated_at": r[6].isoformat() if r[6] else None,
                "source_url": r[7],
                "retrieved_count": int(r[8]),
                "parsed_count": int(r[9]),
                "accepted_count": int(r[10]),
                "rejected_count": int(r[11]),
                "imported_count": int(r[12]),
                "updated_count": int(r[13]),
                "unchanged_count": int(r[14]),
                "matched_count": int(r[15]),
                "unmatched_count": int(r[16]),
                "ambiguous_count": int(r[17]),
                "rating_source": r[18],
                "last_successful_fetch_at": r[19].isoformat() if r[19] else None,
                "error_message": r[20],
            }
            for r in sync_rows
        ],
    }


def compare_opta_and_statsultra(
    conn: psycopg.Connection, *, limit: int = 50
) -> list[dict[str, object]]:
    """Compare Opta men's clubs and StatsUltra side-by-side for shared canonical teams."""
    rows = conn.execute(
        """
        WITH opta_latest AS (
            SELECT DISTINCT ON (canonical_team_id)
                   canonical_team_id, club_name, current_rating, global_rank, observed_date
            FROM football.opta_men_club_rankings
            WHERE canonical_team_id IS NOT NULL
            ORDER BY canonical_team_id, observed_date DESC
        ),
        su_latest AS (
            SELECT DISTINCT ON (canonical_team_id)
                   canonical_team_id, overall_rating, global_rank, observed_date
            FROM football.club_strength_observations
            WHERE provider_code = 'statsultra'
              AND canonical_team_id IS NOT NULL
            ORDER BY canonical_team_id, observed_date DESC
        )
        SELECT o.canonical_team_id::text, o.club_name,
               o.current_rating AS opta_rating, o.global_rank AS opta_rank, o.observed_date,
               s.overall_rating AS statsultra_rating, s.global_rank AS statsultra_rank,
               s.observed_date
        FROM opta_latest o
        JOIN su_latest s ON s.canonical_team_id = o.canonical_team_id
        ORDER BY o.global_rank ASC
        LIMIT %s
        """,
        (limit,),
    ).fetchall()
    return [
        {
            "canonical_team_id": r[0],
            "club_name": r[1],
            "opta_rating": float(r[2]),
            "opta_rank": int(r[3]),
            "opta_observed_date": r[4].isoformat(),
            "statsultra_rating": float(r[5]),
            "statsultra_rank": int(r[6]),
            "statsultra_observed_date": r[7].isoformat(),
            "rating_diff": round(float(r[2]) - float(r[5]), 3),
        }
        for r in rows
    ]


def _latest_succeeded_scope_meta(
    conn: psycopg.Connection, scope: OptaDatasetScope, observed_date: date
) -> tuple[str | None, datetime | None]:
    row = conn.execute(
        """
        SELECT raw_payload_sha256, source_updated_at
        FROM football.opta_power_rankings_sync_runs
        WHERE dataset_scope = %s AND observed_date = %s AND status = 'SUCCEEDED'
        ORDER BY started_at DESC
        LIMIT 1
        """,
        (scope, observed_date),
    ).fetchone()
    if not row:
        return None, None
    return (str(row[0]) if row[0] is not None else None), row[1]


def _previous_club_keys(
    conn: psycopg.Connection, table: str, observed_date: date
) -> set[str]:
    prev = conn.execute(
        f"SELECT MAX(observed_date) FROM {table} WHERE observed_date < %s",
        (observed_date,),
    ).fetchone()
    if not prev or prev[0] is None:
        return set()
    rows = conn.execute(
        f"SELECT contestant_id FROM {table} WHERE observed_date = %s",
        (prev[0],),
    ).fetchall()
    return {str(r[0]) for r in rows}


def _count_existing_mappings(
    conn: psycopg.Connection, table: str, observed_date: date
) -> dict[str, int]:
    rows = conn.execute(
        f"SELECT mapping_status, count(*) FROM {table} WHERE observed_date = %s GROUP BY 1",
        (observed_date,),
    ).fetchall()
    counts = {"MATCHED": 0, "UNMATCHED": 0, "AMBIGUOUS": 0}
    for status, cnt in rows:
        if status in counts:
            counts[str(status)] = int(cnt)
    return counts


def _load_existing_club_rows(
    conn: psycopg.Connection, table: str, observed_date: date
) -> dict[str, tuple[float, int, UUID | None, str]]:
    rows = conn.execute(
        f"""
        SELECT contestant_id, current_rating, global_rank, canonical_team_id, mapping_status
        FROM {table}
        WHERE observed_date = %s
        """,
        (observed_date,),
    ).fetchall()
    return {str(r[0]): (float(r[1]), int(r[2]), r[3], str(r[4])) for r in rows}


def _load_existing_league_rows(
    conn: psycopg.Connection,
    table: str,
    observed_date: date,
    rating_source: str,
) -> dict[str, tuple[float, int | None, UUID | None, str]]:
    rows = conn.execute(
        f"""
        SELECT league_id, season_average_rating, global_rank,
               canonical_competition_id, mapping_status
        FROM {table}
        WHERE observed_date = %s AND rating_source = %s
        """,
        (observed_date, rating_source),
    ).fetchall()
    return {str(r[0]): (float(r[1]), r[2], r[3], str(r[4])) for r in rows}


def _batch_upsert_clubs(
    conn: psycopg.Connection, table: str, params: list[tuple[object, ...]]
) -> None:
    if not params:
        return
    with conn.cursor() as cur:
        cur.executemany(
            f"""
            INSERT INTO {table} (
                observed_date, source_published_date, source_updated_at,
                contestant_id, opta_id, club_name, short_name, full_club_name, club_code,
                country_id, country_name, confederation_id, confederation_name,
                league_id, league_name, canonical_team_id, canonical_competition_id,
                mapping_status, global_rank, confederation_rank, league_global_rank,
                league_confederation_rank, current_rating, highest_season_rating,
                lowest_season_rating, season_average_rating, last_week_rating,
                last_week_global_rank, last_week_confederation_rank,
                rank_7d_delta, rating_7d_delta, tournaments, source_url, raw_payload_sha256
            ) VALUES (
                %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s,
                %s, %s, %s::jsonb, %s, %s
            )
            ON CONFLICT (observed_date, contestant_id) DO UPDATE SET
                source_published_date = EXCLUDED.source_published_date,
                source_updated_at = EXCLUDED.source_updated_at,
                ingested_at = clock_timestamp(),
                opta_id = EXCLUDED.opta_id,
                club_name = EXCLUDED.club_name,
                short_name = EXCLUDED.short_name,
                full_club_name = EXCLUDED.full_club_name,
                club_code = EXCLUDED.club_code,
                country_id = EXCLUDED.country_id,
                country_name = EXCLUDED.country_name,
                confederation_id = EXCLUDED.confederation_id,
                confederation_name = EXCLUDED.confederation_name,
                league_id = EXCLUDED.league_id,
                league_name = EXCLUDED.league_name,
                canonical_team_id = COALESCE(
                    EXCLUDED.canonical_team_id, {table}.canonical_team_id
                ),
                canonical_competition_id = COALESCE(
                    EXCLUDED.canonical_competition_id, {table}.canonical_competition_id
                ),
                mapping_status = EXCLUDED.mapping_status,
                global_rank = EXCLUDED.global_rank,
                confederation_rank = EXCLUDED.confederation_rank,
                league_global_rank = EXCLUDED.league_global_rank,
                league_confederation_rank = EXCLUDED.league_confederation_rank,
                current_rating = EXCLUDED.current_rating,
                highest_season_rating = EXCLUDED.highest_season_rating,
                lowest_season_rating = EXCLUDED.lowest_season_rating,
                season_average_rating = EXCLUDED.season_average_rating,
                last_week_rating = EXCLUDED.last_week_rating,
                last_week_global_rank = EXCLUDED.last_week_global_rank,
                last_week_confederation_rank = EXCLUDED.last_week_confederation_rank,
                rank_7d_delta = EXCLUDED.rank_7d_delta,
                rating_7d_delta = EXCLUDED.rating_7d_delta,
                tournaments = EXCLUDED.tournaments,
                source_url = EXCLUDED.source_url,
                raw_payload_sha256 = EXCLUDED.raw_payload_sha256
            """,
            params,
        )


def _batch_upsert_leagues(
    conn: psycopg.Connection, table: str, params: list[tuple[object, ...]]
) -> None:
    if not params:
        return
    with conn.cursor() as cur:
        cur.executemany(
            f"""
            INSERT INTO {table} (
                observed_date, source_published_date, source_updated_at,
                league_id, league_name, country_id, country_name,
                confederation_id, confederation_name, canonical_competition_id,
                mapping_status, league_size, global_rank, last_week_global_rank,
                confederation_rank, last_week_confederation_rank,
                season_average_rating, last_week_season_average_rating,
                top_10_rating, top_5_rating, rank_7d_delta, rating_7d_delta,
                rating_source, derivation_method, completeness_ratio,
                source_url, raw_payload_sha256
            ) VALUES (
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s,
                %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s
            )
            ON CONFLICT (observed_date, league_id, rating_source) DO UPDATE SET
                source_published_date = EXCLUDED.source_published_date,
                source_updated_at = EXCLUDED.source_updated_at,
                ingested_at = clock_timestamp(),
                league_name = EXCLUDED.league_name,
                country_id = EXCLUDED.country_id,
                country_name = EXCLUDED.country_name,
                confederation_id = EXCLUDED.confederation_id,
                confederation_name = EXCLUDED.confederation_name,
                canonical_competition_id = COALESCE(
                    EXCLUDED.canonical_competition_id, {table}.canonical_competition_id
                ),
                mapping_status = EXCLUDED.mapping_status,
                league_size = EXCLUDED.league_size,
                global_rank = EXCLUDED.global_rank,
                last_week_global_rank = EXCLUDED.last_week_global_rank,
                confederation_rank = EXCLUDED.confederation_rank,
                last_week_confederation_rank = EXCLUDED.last_week_confederation_rank,
                season_average_rating = EXCLUDED.season_average_rating,
                last_week_season_average_rating = EXCLUDED.last_week_season_average_rating,
                top_10_rating = EXCLUDED.top_10_rating,
                top_5_rating = EXCLUDED.top_5_rating,
                rank_7d_delta = EXCLUDED.rank_7d_delta,
                rating_7d_delta = EXCLUDED.rating_7d_delta,
                derivation_method = EXCLUDED.derivation_method,
                completeness_ratio = EXCLUDED.completeness_ratio,
                source_url = EXCLUDED.source_url,
                raw_payload_sha256 = EXCLUDED.raw_payload_sha256
            """,
            params,
        )


def _insert_opta_sync_run(
    conn: psycopg.Connection,
    result: OptaDatasetSyncResult,
    *,
    scheduled_for: datetime,
) -> None:
    conn.execute(
        """
        INSERT INTO football.opta_power_rankings_sync_runs (
            dataset_scope, gender, status, freshness_status, scheduled_for,
            observed_date, source_published_date, source_updated_at, source_url,
            retrieved_count, parsed_count, accepted_count, rejected_count,
            imported_count, updated_count, unchanged_count,
            matched_count, unmatched_count, ambiguous_count, missing_count,
            rating_source, raw_payload_sha256, finished_at
        ) VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, clock_timestamp()
        )
        """,
        (
            result.dataset_scope,
            result.gender,
            result.status,
            result.freshness_status,
            scheduled_for,
            result.observed_date,
            result.source_published_date,
            result.source_updated_at,
            result.source_url,
            result.retrieved_count,
            result.parsed_count,
            result.accepted_count,
            result.rejected_count,
            result.imported_count,
            result.updated_count,
            result.unchanged_count,
            result.matched_count,
            result.unmatched_count,
            result.ambiguous_count,
            result.missing_count,
            result.rating_source,
            result.raw_payload_sha256,
        ),
    )


def _record_failed_opta_run(
    conn: psycopg.Connection,
    *,
    scope: OptaDatasetScope,
    gender: OptaGender,
    scheduled_for: datetime,
    observed_date: date,
    source_url: str | None,
    error_message: str,
) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO football.opta_power_rankings_sync_runs (
                dataset_scope, gender, status, freshness_status, scheduled_for,
                observed_date, source_url, error_message, finished_at
            ) VALUES (
                %s, %s, 'FAILED', 'UNKNOWN', %s,
                %s, %s, %s, clock_timestamp()
            )
            """,
            (scope, gender, scheduled_for, observed_date, source_url, error_message[:1000]),
        )
