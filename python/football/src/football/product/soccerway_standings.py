"""Automated, checkpointed standings ingestion and coverage reporting for Soccerway."""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg import Error as PsycopgError

from football.identity.resolver import IdentityResolver
from football.product.standings_backfill import (
    _lookup_team_id,
    sync_latest_product_standings_from_snapshots,
)
from football.product.standings_snapshots import (
    CompetitionTeamIndex,
    StandingRowInput,
    ValidatedStandingTable,
    load_competition_team_index,
    lock_competition_for_standings,
    persist_standings_snapshot,
    validate_snapshot_promotion,
    validate_standing_table,
)
from football.product.sync_storage import _normalize_standing_scope
from football.providers.base import ProviderFetchError
from football.providers.soccerway import SoccerwayClient, SoccerwayStandingTable

_DEFAULT_LOOKUP_TEAM_ID = _lookup_team_id

SOCCERWAY_PROVIDER = "soccerway"
_STANDINGS_SYNC_PREFIX = "standings-sync:"
_ACTIVE_REFRESH_INTERVAL = timedelta(hours=6)
_SWEEP_REFRESH_INTERVAL = timedelta(hours=24)
_NO_FEED_RECHECK_INTERVAL = timedelta(days=7)
_NO_STANDINGS_EXPECTED_RECHECK_INTERVAL = timedelta(days=30)
_BASE_BACKOFF_MINUTES = 15
_MAX_BACKOFF_HOURS = 6

_NO_FEED_ERROR = "NO_STANDINGS_FEED"
_NO_STANDINGS_EXPECTED_STATUS = "NO_STANDINGS_EXPECTED"
_KNOCKOUT_ROUND_RE = (
    r"\m(knockout|playoffs?|play offs?|round of (128|64|32|16)|last (32|16)"
    r"|quarter ?finals?|1/4 finals?|semi ?finals?|1/2 finals?|third place"
    r"|3rd place|preliminary|qualifying|qualification|replays?|finals?)\M"
)
_UNMAPPED_TEAM_ERROR = "UNMAPPED_TEAM"
_DUPLICATE_DATA_ERROR = "DUPLICATE_DATA"
_AMBIGUOUS_IDENTITY_ERROR = "AMBIGUOUS_IDENTITY"
_INCOMPLETE_TABLE_ERROR = "INCOMPLETE_TABLE"
_PARSE_ERROR = "PARSE_ERROR"
_FETCH_ERROR = "FETCH_ERROR"
_RATE_LIMITED_ERROR = "RATE_LIMITED"
_PERSISTENCE_ERROR = "PERSISTENCE_ERROR"

_SYNTHETIC_RANKING_RE = re.compile(
    r"^ranking of (?:second|third|fourth|fifth|2nd|3rd|4th|5th)[- ]placed teams$",
    re.IGNORECASE,
)
_NO_STANDINGS_EXPECTED_NAME_RE = re.compile(
    r"\b(?:cup|copa|coppa|coupe|pokal|pokalen|beker|taca|taça|trophy|knockout"
    r"|super\s+cup|trofeo\s+de\s+campeones|friendl(?:y|ies))\b",
    re.IGNORECASE,
)


def _is_no_standings_expected(
    connection: Connection[Any],
    comp_id: UUID,
    comp_type: str,
    comp_name: str,
) -> bool:
    """Return True for pure knockout cups, super cups, and friendlies without group stages."""
    if comp_type not in {"CUP", "FRIENDLY"} and not _NO_STANDINGS_EXPECTED_NAME_RE.search(
        comp_name
    ):
        return False
    row = connection.execute(
        """
        SELECT 1
        FROM football.product_fixtures
        WHERE competition_id = %s
          AND (round_name ILIKE '%%group%%' OR round_name ILIKE '%%league phase%%')
        LIMIT 1
        """,
        (comp_id,),
    ).fetchone()
    return row is None


def _backoff_interval(failed_requests: int) -> timedelta:
    exponent = max(0, min(failed_requests - 1, 6))
    minutes = min(_MAX_BACKOFF_HOURS * 60, _BASE_BACKOFF_MINUTES * (2**exponent))
    return timedelta(minutes=minutes)


def _is_synthetic_ranking_table(group_name: str) -> bool:
    return bool(_SYNTHETIC_RANKING_RE.match(group_name.strip()))


def _route_division_label(route: str) -> str:
    slug = route.split("/", 1)[1] if "/" in route else route
    return slug.replace("-", " ").strip()


def _record_sync_checkpoint(
    connection: Connection[Any],
    competition_id: UUID,
    *,
    observed_at: datetime,
    next_attempt_at: datetime,
    succeeded: bool,
    error: str | None,
    reset_failures: bool,
    provider_code: str = SOCCERWAY_PROVIDER,
) -> None:
    resource_name = f"{_STANDINGS_SYNC_PREFIX}{competition_id}"
    connection.execute(
        """
        INSERT INTO football.product_provider_refresh_state (
            provider_code, resource_name, last_attempt_at, last_success_at,
            next_attempt_at, failed_requests, last_error
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s
        )
        ON CONFLICT (provider_code, resource_name) DO UPDATE SET
            last_attempt_at = EXCLUDED.last_attempt_at,
            last_success_at = CASE
                WHEN EXCLUDED.last_success_at IS NOT NULL THEN EXCLUDED.last_success_at
                ELSE football.product_provider_refresh_state.last_success_at
            END,
            next_attempt_at = EXCLUDED.next_attempt_at,
            failed_requests = CASE
                WHEN %s THEN 0
                ELSE football.product_provider_refresh_state.failed_requests + 1
            END,
            last_error = EXCLUDED.last_error
        """,
        (
            provider_code,
            resource_name,
            observed_at,
            observed_at if succeeded else None,
            next_attempt_at,
            0 if reset_failures else 1,
            error,
            reset_failures,
        ),
    )


def _resolve_table_team_ids(
    connection: Connection[Any],
    team_index: CompetitionTeamIndex,
    table: SoccerwayStandingTable,
    observed_at: datetime,
) -> tuple[list[UUID | None], list[str]]:
    resolved_ids: list[UUID | None] = [None] * len(table.rows)
    mapped_ids: list[UUID | None] = []
    claimed_ids: set[UUID] = set()
    batched_bindings = (
        IdentityResolver(connection).provider_team_bindings(
            SOCCERWAY_PROVIDER,
            [row.provider_team_id for row in table.rows],
            at=observed_at,
        )
        if _lookup_team_id is _DEFAULT_LOOKUP_TEAM_ID
        else None
    )
    for idx, row in enumerate(table.rows):
        if batched_bindings is not None:
            binding = batched_bindings.get(row.provider_team_id)
            mapped_id = binding.canonical_id if binding is not None else None
        else:
            mapped_id = _lookup_team_id(
                connection, SOCCERWAY_PROVIDER, row.provider_team_id, observed_at
            )
        mapped_ids.append(mapped_id)
        mapped_recent = (
            team_index.verified_fixture_counts.get(mapped_id, 0)
            if mapped_id is not None and team_index.verified_fixture_counts is not None
            else 1
        )
        if mapped_id is not None and mapped_id in team_index.verified_ids and mapped_recent > 0:
            resolved_ids[idx] = mapped_id
            claimed_ids.add(mapped_id)

    unmapped: list[str] = []
    for idx, row in enumerate(table.rows):
        if resolved_ids[idx] is not None:
            continue
        tid = team_index.resolve(
            mapped_ids[idx],
            (row.team_name,),
            exclude_ids=frozenset(claimed_ids),
        )
        if tid is None:
            unmapped.append(f"{row.team_name}({row.provider_team_id})")
        else:
            resolved_ids[idx] = tid
            claimed_ids.add(tid)
    return resolved_ids, unmapped


def _build_validated_rows(
    table: SoccerwayStandingTable, resolved_ids: list[UUID | None]
) -> tuple[list[StandingRowInput] | None, str | None]:
    seen_provider_ids: dict[str, StandingRowInput] = {}
    seen_canonical_ids: dict[UUID, str] = {}
    row_inputs: list[StandingRowInput] = []
    for idx, row in enumerate(table.rows):
        team_id = resolved_ids[idx]
        assert team_id is not None
        sri = StandingRowInput(
            team_id=team_id,
            position=row.position,
            played=row.played,
            won=row.won,
            drawn=row.drawn,
            lost=row.lost,
            goals_for=row.goals_for,
            goals_against=row.goals_against,
            goal_difference=row.goal_difference,
            points=row.points,
        )
        if row.provider_team_id in seen_provider_ids:
            if seen_provider_ids[row.provider_team_id] != sri:
                return (
                    None,
                    f"{_DUPLICATE_DATA_ERROR}: conflicting rows for "
                    f"{row.team_name}({row.provider_team_id})",
                )
            continue
        seen_provider_ids[row.provider_team_id] = sri
        if team_id in seen_canonical_ids:
            other = seen_canonical_ids[team_id]
            return (
                None,
                f"{_AMBIGUOUS_IDENTITY_ERROR}: {row.team_name}({row.provider_team_id}) "
                f"collided with {other}",
            )
        seen_canonical_ids[team_id] = f"{row.team_name}({row.provider_team_id})"
        row_inputs.append(sri)
    return row_inputs, None


def _resolve_soccerway_table(
    connection: Connection[Any],
    team_index: CompetitionTeamIndex,
    table: SoccerwayStandingTable,
    *,
    multi_group: bool,
    multi_stage: bool,
    season_label: str,
    observed_at: datetime,
) -> tuple[ValidatedStandingTable | None, str | None]:
    stage, group_name = _normalize_standing_scope(
        table.stage_name, table.group_name, multi_group=multi_group, multi_stage=multi_stage
    )
    if multi_group and not group_name:
        return (
            None,
            f"{_INCOMPLETE_TABLE_ERROR}: missing group name for stage {table.stage_name!r}",
        )

    resolved_ids, unmapped = _resolve_table_team_ids(connection, team_index, table, observed_at)
    if unmapped:
        sample = ", ".join(unmapped[:3])
        return None, f"{_UNMAPPED_TEAM_ERROR}: {len(unmapped)}/{len(table.rows)} [{sample}]"

    row_inputs, dup_err = _build_validated_rows(table, resolved_ids)
    if row_inputs is None:
        return None, dup_err

    validated = validate_standing_table(stage, group_name, row_inputs, season_label=season_label)
    if validated is None:
        return (
            None,
            f"{_INCOMPLETE_TABLE_ERROR}: invalid or non-contiguous rows ({len(row_inputs)})",
        )
    return validated, None


def _is_not_found_error(exc: Exception) -> bool:
    text = str(exc)
    return "http_status=404" in text or "HTTP Error 404" in text


def _is_rate_limited_error(exc: Exception) -> bool:
    text = str(exc)
    return "http_status=429" in text or "HTTP Error 429" in text


def _validate_and_check_partial_table(
    connection: Connection[Any],
    team_index: CompetitionTeamIndex,
    table: SoccerwayStandingTable,
    *,
    comp_id: UUID,
    multi_group: bool,
    multi_stage: bool,
    season_label: str,
    observed_at: datetime,
) -> tuple[ValidatedStandingTable | None, str | None]:
    validated, err = _resolve_soccerway_table(
        connection,
        team_index,
        table,
        multi_group=multi_group,
        multi_stage=multi_stage,
        season_label=season_label,
        observed_at=observed_at,
    )
    if validated is None:
        return None, err
    lock_competition_for_standings(connection, comp_id)
    expected_ids = team_index.active_ids if (not multi_group and not multi_stage) else None
    check = validate_snapshot_promotion(
        connection,
        comp_id,
        season_label,
        validated,
        expected_team_ids=expected_ids,
    )
    if not check.allowed:
        persist_standings_snapshot(
            connection,
            comp_id,
            season_label,
            validated,
            SOCCERWAY_PROVIDER,
            table.fetched_at or observed_at,
            source_kind="PROVIDER_OBSERVED",
            validation_status="INCOMPLETE",
        )
        return (
            None,
            (
                f"{_INCOMPLETE_TABLE_ERROR}: {check.reason} "
                f"({check.new_team_count} vs prev={check.previous_team_count}, "
                f"overlap={check.overlap_count})"
            ),
        )
    return validated, None


def _persist_competition_tables(
    connection: Connection[Any],
    comp_id: UUID,
    season_label: str,
    tables: list[SoccerwayStandingTable],
    observed_at: datetime,
    summary: dict[str, Any],
) -> tuple[int, int, str | None]:
    real_tables = [t for t in tables if not _is_synthetic_ranking_table(t.group_name)]
    synthetic_skipped = len(tables) - len(real_tables)
    summary["synthetic_tables_skipped"] = (
        summary.get("synthetic_tables_skipped", 0) + synthetic_skipped
    )

    if not real_tables:
        return 0, synthetic_skipped, _NO_FEED_ERROR

    team_index = load_competition_team_index(connection, comp_id, provider_code=SOCCERWAY_PROVIDER)
    groups_by_stage: dict[str, set[str]] = {}
    tables_by_stage: dict[str, int] = {}
    distinct_stages: set[str] = set()
    for t in real_tables:
        stage_key = t.stage_name.strip().lower()
        if stage_key:
            distinct_stages.add(stage_key)
        tables_by_stage[stage_key] = tables_by_stage.get(stage_key, 0) + 1
        if t.group_name.strip():
            groups_by_stage.setdefault(stage_key, set()).add(t.group_name.strip().lower())
    multi_stage = len(distinct_stages) > 1

    persisted = 0
    skipped = 0
    first_error: str | None = None
    for table in real_tables:
        stage_key = table.stage_name.strip().lower()
        stage_multi_group = (
            len(groups_by_stage.get(stage_key, ())) > 1 or tables_by_stage.get(stage_key, 0) > 1
        )
        validated, err = _validate_and_check_partial_table(
            connection,
            team_index,
            table,
            comp_id=comp_id,
            multi_group=stage_multi_group,
            multi_stage=multi_stage,
            season_label=season_label,
            observed_at=observed_at,
        )
        if validated is None:
            skipped += 1
            if first_error is None:
                first_error = err
            continue
        snap_id = persist_standings_snapshot(
            connection,
            comp_id,
            season_label,
            validated,
            SOCCERWAY_PROVIDER,
            table.fetched_at or observed_at,
            source_kind="PROVIDER_OBSERVED",
        )
        if snap_id is not None:
            persisted += 1
    summary["tables_persisted"] += persisted
    summary["tables_skipped"] += skipped
    return persisted, skipped, first_error


def _bump_failure_summary(summary: dict[str, Any], error_text: str) -> None:
    if error_text.startswith(_UNMAPPED_TEAM_ERROR):
        summary["unmapped_team"] += 1
    elif error_text.startswith(_DUPLICATE_DATA_ERROR):
        summary["duplicate_data"] += 1
    elif error_text.startswith(_AMBIGUOUS_IDENTITY_ERROR):
        summary["ambiguous_identity"] += 1
    elif error_text.startswith(_INCOMPLETE_TABLE_ERROR):
        summary["incomplete_table"] += 1
    elif error_text.startswith(_RATE_LIMITED_ERROR):
        summary["rate_limited"] += 1
    elif error_text.startswith(_PARSE_ERROR):
        summary["parse_error"] += 1
    elif error_text.startswith(_PERSISTENCE_ERROR):
        summary["persistence_error"] += 1
    else:
        summary["fetch_error"] += 1
    summary["incomplete_or_unmapped"] += 1


def _fetch_routes_tables(
    client: SoccerwayClient, routes: list[str]
) -> tuple[list[SoccerwayStandingTable], list[str]]:
    all_tables: list[SoccerwayStandingTable] = []
    multi_route = len(routes) > 1
    fetch_errors: list[str] = []
    for route in routes:
        try:
            fetched = client.standings(route)
        except (ProviderFetchError, OSError, ValueError) as exc:
            if _is_not_found_error(exc):
                continue
            prefix = _RATE_LIMITED_ERROR if _is_rate_limited_error(exc) else _FETCH_ERROR
            if isinstance(exc, ValueError):
                prefix = _PARSE_ERROR
            msg = (str(exc).splitlines() or [type(exc).__name__])[0][:240]
            fetch_errors.append(f"{prefix}: {msg}")
            continue
        if multi_route:
            div_label = _route_division_label(route)
            fetched = [
                replace(t, group_name=t.group_name if t.group_name.strip() else div_label)
                for t in fetched
            ]
        all_tables.extend(fetched)
    return all_tables, fetch_errors


def _record_fetch_failure(
    connection: Connection[Any],
    comp_id: UUID,
    comp_name: str,
    err_msg: str,
    observed_at: datetime,
    failed_requests: int,
    summary: dict[str, Any],
) -> None:
    summary["errors"].append(f"{comp_name}: {err_msg}")
    summary["transient_failures"] += 1
    if err_msg.startswith(_RATE_LIMITED_ERROR):
        summary["rate_limited"] += 1
    elif err_msg.startswith(_PARSE_ERROR):
        summary["parse_error"] += 1
    else:
        summary["fetch_error"] += 1
    with connection.transaction():
        _record_sync_checkpoint(
            connection,
            comp_id,
            observed_at=observed_at,
            next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
            succeeded=False,
            error=err_msg,
            reset_failures=False,
        )


def _sync_one_competition(
    connection: Connection[Any],
    client: SoccerwayClient,
    *,
    comp_id: UUID,
    comp_name: str,
    season_label: str,
    routes: list[str],
    is_active: bool,
    failed_requests: int,
    summary: dict[str, Any],
    comp_type: str = "UNKNOWN",
) -> bool:
    observed_at = datetime.now(UTC)
    effective_season = (
        season_label if season_label and season_label != "Unknown" else str(observed_at.year)
    )
    all_tables, fetch_errors = _fetch_routes_tables(client, routes)

    if not all_tables and fetch_errors:
        _record_fetch_failure(
            connection,
            comp_id,
            comp_name,
            fetch_errors[0][:300],
            observed_at,
            failed_requests,
            summary,
        )
        return False

    if not all_tables:
        with connection.transaction():
            expected_none = _is_no_standings_expected(connection, comp_id, comp_type, comp_name)
            status = _NO_STANDINGS_EXPECTED_STATUS if expected_none else _NO_FEED_ERROR
            interval = (
                _NO_STANDINGS_EXPECTED_RECHECK_INTERVAL
                if expected_none
                else _NO_FEED_RECHECK_INTERVAL
            )
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + interval,
                succeeded=False,
                error=status,
                reset_failures=True,
            )
        summary["no_standings_expected" if expected_none else "no_standings_feed"] += 1
        return False

    try:
        with connection.transaction():
            persisted, skipped, table_error = _persist_competition_tables(
                connection, comp_id, effective_season, all_tables, observed_at, summary
            )
            if persisted > 0:
                sync_latest_product_standings_from_snapshots(connection, [comp_id])
                summary["competitions_updated"] += 1
                summary["latest_updated"] += 1
                if skipped > 0 and table_error is not None:
                    err_msg = table_error[:300]
                    _record_sync_checkpoint(
                        connection,
                        comp_id,
                        observed_at=observed_at,
                        next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
                        succeeded=False,
                        error=err_msg,
                        reset_failures=False,
                    )
                    _bump_failure_summary(summary, err_msg)
                    return False
                next_at = observed_at + (
                    _ACTIVE_REFRESH_INTERVAL if is_active else _SWEEP_REFRESH_INTERVAL
                )
                _record_sync_checkpoint(
                    connection,
                    comp_id,
                    observed_at=observed_at,
                    next_attempt_at=next_at,
                    succeeded=True,
                    error=None,
                    reset_failures=True,
                )
                return True
            if table_error == _NO_FEED_ERROR:
                expected_none = _is_no_standings_expected(connection, comp_id, comp_type, comp_name)
                status = _NO_STANDINGS_EXPECTED_STATUS if expected_none else _NO_FEED_ERROR
                interval = (
                    _NO_STANDINGS_EXPECTED_RECHECK_INTERVAL
                    if expected_none
                    else _NO_FEED_RECHECK_INTERVAL
                )
                _record_sync_checkpoint(
                    connection,
                    comp_id,
                    observed_at=observed_at,
                    next_attempt_at=observed_at + interval,
                    succeeded=False,
                    error=status,
                    reset_failures=True,
                )
                summary["no_standings_expected" if expected_none else "no_standings_feed"] += 1
                return False
            err_msg = (table_error or _INCOMPLETE_TABLE_ERROR)[:300]
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
                succeeded=False,
                error=err_msg,
                reset_failures=False,
            )
            _bump_failure_summary(summary, err_msg)
            return False
    except PsycopgError as exc:
        short = (str(exc).splitlines() or [type(exc).__name__])[0][:240]
        err_msg = f"{_PERSISTENCE_ERROR}: {short}"
        summary["errors"].append(f"{comp_name} (db): {err_msg}")
        summary["transient_failures"] += 1
        summary["persistence_error"] += 1
        with connection.transaction():
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
                succeeded=False,
                error=err_msg[:300],
                reset_failures=False,
            )
        return False


def _query_due_competitions(
    connection: Connection[Any],
    *,
    competition: str | None,
    limit: int | None,
    force: bool,
) -> list[tuple[Any, ...]]:
    filters = ["p.code = %s", "cpm.valid_to IS NULL"]
    params: list[Any] = [
        SOCCERWAY_PROVIDER,
        SOCCERWAY_PROVIDER,
        _STANDINGS_SYNC_PREFIX,
        SOCCERWAY_PROVIDER,
    ]
    if competition:
        filters.append("(c.name ILIKE %s OR c.competition_id::text = %s)")
        params.extend([f"%{competition}%", competition])
    if not force:
        filters.append("(ss.next_attempt_at IS NULL OR ss.next_attempt_at <= clock_timestamp())")

    limit_sql = ""
    if limit is not None:
        limit_sql = "LIMIT %s"
        params.append(limit)

    return connection.execute(
        f"""
        WITH mapped AS (
            SELECT
                c.competition_id,
                c.name,
                c.season_label,
                c.competition_type,
                ARRAY_AGG(
                    DISTINCT split_part(rt.resource_name, ':', 3)
                    ORDER BY split_part(rt.resource_name, ':', 3)
                ) AS routes,
                ss.last_attempt_at,
                ss.last_success_at,
                COALESCE(ss.failed_requests, 0) AS failed_requests,
                EXISTS (
                    SELECT 1
                    FROM football.product_fixtures f
                    WHERE f.competition_id = c.competition_id
                      AND f.kickoff_at >= clock_timestamp() - interval '7 days'
                      AND f.kickoff_at <= clock_timestamp() + interval '14 days'
                ) AS is_active,
                CASE
                    WHEN ss.last_attempt_at IS NULL THEN 0
                    WHEN EXISTS (
                        SELECT 1
                        FROM football.product_fixtures f
                        WHERE f.competition_id = c.competition_id
                          AND f.status IN ('FINISHED', 'AWARDED')
                          AND f.updated_at > COALESCE(ss.last_success_at, '-infinity'::timestamptz)
                    ) THEN 1
                    WHEN EXISTS (
                        SELECT 1
                        FROM football.product_fixtures f
                        WHERE f.competition_id = c.competition_id
                          AND f.kickoff_at >= clock_timestamp() - interval '7 days'
                          AND f.kickoff_at <= clock_timestamp() + interval '14 days'
                    ) THEN 2
                    ELSE 3
                END AS priority_tier
            FROM football.competition_provider_mappings cpm
            JOIN football.providers p ON p.id = cpm.provider_id
            JOIN football.product_competitions c
              ON c.competition_id = football.product_competition_root(cpm.competition_id)
            JOIN football.product_provider_refresh_state rt
              ON rt.provider_code = %s
             AND rt.resource_name LIKE 'competition-route:' || cpm.provider_competition_id || ':%%'
            LEFT JOIN football.product_provider_refresh_state ss
              ON ss.provider_code = %s
             AND ss.resource_name = %s || c.competition_id::text
            WHERE {" AND ".join(filters)}
            GROUP BY c.competition_id, c.name, c.season_label, c.competition_type,
                     ss.last_attempt_at, ss.last_success_at, ss.failed_requests
        )
        SELECT competition_id, name, season_label, routes, is_active, failed_requests,
               competition_type
        FROM mapped
        ORDER BY priority_tier ASC, last_attempt_at ASC NULLS FIRST, name ASC
        {limit_sql}
        """,
        params,
    ).fetchall()


def sync_soccerway_standings(
    connection: Connection[Any],
    client: SoccerwayClient,
    *,
    competition: str | None = None,
    limit: int | None = 50,
    force: bool = False,
    delay_seconds: float = 0.0,
) -> dict[str, Any]:
    """Discover and synchronize Soccerway standings across all eligible mapped competitions."""
    eligible_row = connection.execute(
        """
        SELECT COUNT(DISTINCT football.product_competition_root(cpm.competition_id))
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        WHERE p.code = %s AND cpm.valid_to IS NULL
        """,
        (SOCCERWAY_PROVIDER,),
    ).fetchone()
    total_eligible = int(eligible_row[0]) if eligible_row is not None else 0

    rows = _query_due_competitions(connection, competition=competition, limit=limit, force=force)
    summary: dict[str, Any] = {
        "total_eligible_competitions": total_eligible,
        "competitions_attempted": len(rows),
        "competitions_updated": 0,
        "tables_persisted": 0,
        "tables_skipped": 0,
        "synthetic_tables_skipped": 0,
        "no_standings_feed": 0,
        "no_standings_expected": 0,
        "incomplete_or_unmapped": 0,
        "unmapped_team": 0,
        "duplicate_data": 0,
        "ambiguous_identity": 0,
        "incomplete_table": 0,
        "parse_error": 0,
        "fetch_error": 0,
        "rate_limited": 0,
        "persistence_error": 0,
        "transient_failures": 0,
        "latest_updated": 0,
        "errors": [],
    }
    for idx, row_tuple in enumerate(rows):
        comp_id, comp_name, season_label, raw_routes, is_active, failed_requests = row_tuple[:6]
        comp_type = str(row_tuple[6]) if len(row_tuple) > 6 and row_tuple[6] else "UNKNOWN"
        if idx > 0 and delay_seconds > 0:
            time.sleep(delay_seconds)
        routes = [r for r in (raw_routes or []) if isinstance(r, str) and r]
        if not routes:
            continue
        _sync_one_competition(
            connection,
            client,
            comp_id=cast(UUID, comp_id),
            comp_name=str(comp_name),
            season_label=str(season_label),
            routes=routes,
            is_active=bool(is_active),
            failed_requests=int(failed_requests or 0),
            summary=summary,
            comp_type=comp_type,
        )
    return summary


def standings_coverage_report(connection: Connection[Any]) -> dict[str, Any]:
    """Return a global standings coverage and sync-health report across all mapped competitions."""
    totals = connection.execute(
        """
        WITH mapped AS (
            SELECT DISTINCT
                c.competition_id,
                c.continent,
                EXISTS (
                    SELECT 1
                    FROM football.product_provider_refresh_state rt
                    WHERE rt.provider_code = %s
                      AND rt.resource_name LIKE
                          'competition-route:' || cpm.provider_competition_id || ':%%'
                ) AS has_route,
                EXISTS (
                    SELECT 1
                    FROM football.product_standings_snapshots s
                    WHERE s.competition_id = c.competition_id
                      AND s.source_kind = 'PROVIDER_OBSERVED'
                      AND s.validation_status = 'COMPLETE'
                ) AS has_snapshot,
                EXISTS (
                    SELECT 1
                    FROM football.product_standings_snapshots s
                    WHERE s.competition_id = c.competition_id
                      AND s.source_kind = 'PROVIDER_OBSERVED'
                      AND s.validation_status = 'COMPLETE'
                      AND s.captured_at >= clock_timestamp() - interval '24 hours'
                ) AS fresh_24h,
                ss.last_attempt_at,
                ss.last_error,
                COALESCE(ss.failed_requests, 0) AS failed_requests
            FROM football.competition_provider_mappings cpm
            JOIN football.providers p ON p.id = cpm.provider_id
            JOIN football.product_competitions c
              ON c.competition_id = football.product_competition_root(cpm.competition_id)
            LEFT JOIN football.product_provider_refresh_state ss
              ON ss.provider_code = %s
             AND ss.resource_name = %s || c.competition_id::text
            WHERE p.code = %s AND cpm.valid_to IS NULL
        )
        SELECT
            continent,
            COUNT(*) AS total_mapped,
            COUNT(*) FILTER (WHERE has_route) AS with_route,
            COUNT(*) FILTER (WHERE NOT has_route) AS without_route,
            COUNT(*) FILTER (WHERE has_snapshot) AS with_observed_snapshot,
            COUNT(*) FILTER (
                WHERE has_snapshot AND last_error IS NOT NULL
                  AND last_error NOT IN (%s, %s)
            ) AS with_observed_snapshot_and_error,
            COUNT(*) FILTER (WHERE fresh_24h) AS fresh_within_24h,
            COUNT(*) FILTER (WHERE has_snapshot AND NOT fresh_24h) AS stale_over_24h,
            COUNT(*) FILTER (WHERE last_attempt_at IS NULL) AS never_synced,
            COUNT(*) FILTER (WHERE last_error = %s) AS no_standings_feed,
            COUNT(*) FILTER (
                WHERE last_error = 'INCOMPLETE_OR_UNMAPPED_TABLE'
                   OR last_error LIKE 'UNMAPPED_TEAM%%'
                   OR last_error LIKE 'DUPLICATE_DATA%%'
                   OR last_error LIKE 'AMBIGUOUS_IDENTITY%%'
                   OR last_error LIKE 'INCOMPLETE_TABLE%%'
            ) AS incomplete_or_unmapped,
            COUNT(*) FILTER (WHERE last_error LIKE 'UNMAPPED_TEAM%%') AS unmapped_team,
            COUNT(*) FILTER (WHERE last_error LIKE 'DUPLICATE_DATA%%') AS duplicate_data,
            COUNT(*) FILTER (WHERE last_error LIKE 'AMBIGUOUS_IDENTITY%%') AS ambiguous_identity,
            COUNT(*) FILTER (WHERE last_error LIKE 'INCOMPLETE_TABLE%%') AS incomplete_table,
            COUNT(*) FILTER (WHERE last_error LIKE 'PARSE_ERROR%%') AS parse_error,
            COUNT(*) FILTER (WHERE last_error LIKE 'FETCH_ERROR%%') AS fetch_error,
            COUNT(*) FILTER (WHERE last_error LIKE 'RATE_LIMITED%%') AS rate_limited,
            COUNT(*) FILTER (WHERE last_error LIKE 'PERSISTENCE_ERROR%%') AS persistence_error,
            COUNT(*) FILTER (
                WHERE failed_requests > 0
                  AND last_error IS DISTINCT FROM 'INCOMPLETE_OR_UNMAPPED_TABLE'
                  AND last_error NOT LIKE 'UNMAPPED_TEAM%%'
                  AND last_error NOT LIKE 'INCOMPLETE_TABLE%%'
            ) AS transient_failures
        FROM mapped
        GROUP BY continent
        ORDER BY total_mapped DESC, continent ASC
        """,
        (
            SOCCERWAY_PROVIDER,
            SOCCERWAY_PROVIDER,
            _STANDINGS_SYNC_PREFIX,
            SOCCERWAY_PROVIDER,
            _NO_FEED_ERROR,
            _NO_STANDINGS_EXPECTED_STATUS,
            _NO_FEED_ERROR,
        ),
    ).fetchall()

    provider_rows = connection.execute(
        """
        SELECT source_provider_code,
               COUNT(DISTINCT competition_id) AS competitions,
               COUNT(*) AS snapshots
        FROM football.product_standings_snapshots
        WHERE source_kind = 'PROVIDER_OBSERVED'
          AND validation_status = 'COMPLETE'
        GROUP BY source_provider_code
        ORDER BY competitions DESC
        """
    ).fetchall()

    mapped_by_provider_rows = connection.execute(
        """
        SELECT p.code, COUNT(DISTINCT football.product_competition_root(cpm.competition_id))
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        WHERE cpm.valid_to IS NULL
        GROUP BY p.code
        ORDER BY 2 DESC
        """
    ).fetchall()

    knockout_re = _KNOCKOUT_ROUND_RE
    fixture_row = connection.execute(
        """
        WITH vf AS (
            SELECT f.fixture_id, f.competition_id, c.competition_type,
                   COALESCE(f.round_name, '') AS round_name,
                   (
                       c.competition_type = 'CUP'
                       OR lower(COALESCE(f.round_name, '')) ~ %s
                   ) AS is_cup_or_knockout,
                   football.product_team_merge_at(f.home_team_id, statement_timestamp()) AS home_id,
                   football.product_team_merge_at(f.away_team_id, statement_timestamp()) AS away_id
            FROM football.product_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            WHERE f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
        ),
        snap_teams AS (
            SELECT DISTINCT s.competition_id,
                   football.product_team_merge_at(e.team_id, statement_timestamp()) AS team_id
            FROM football.product_standings_snapshots s
            JOIN football.product_standings_snapshot_entries e ON e.snapshot_id = s.snapshot_id
            WHERE s.source_kind = 'PROVIDER_OBSERVED'
              AND s.validation_status = 'COMPLETE'
              AND s.source_provider_code <> 'matchforge_results'
              AND s.captured_at >= clock_timestamp() - interval '14 days'
        ),
        sync_err AS (
            SELECT replace(resource_name, 'standings-sync:', '')::uuid AS competition_id,
                   last_error
            FROM football.product_provider_refresh_state
            WHERE provider_code = 'soccerway'
              AND resource_name LIKE 'standings-sync:%%'
        ),
        cov AS (
            SELECT vf.*,
                   se.last_error,
                   (
                       EXISTS (
                           SELECT 1 FROM snap_teams t
                           WHERE t.competition_id = vf.competition_id AND t.team_id = vf.home_id
                       )
                       OR EXISTS (
                           SELECT 1 FROM football.product_standings s
                           WHERE s.competition_id = vf.competition_id
                             AND football.product_team_merge_at(s.team_id, statement_timestamp())
                                 = vf.home_id
                             AND s.source_provider_code <> 'matchforge_results'
                       )
                   ) AS has_h,
                   (
                       EXISTS (
                           SELECT 1 FROM snap_teams t
                           WHERE t.competition_id = vf.competition_id AND t.team_id = vf.away_id
                       )
                       OR EXISTS (
                           SELECT 1 FROM football.product_standings s
                           WHERE s.competition_id = vf.competition_id
                             AND football.product_team_merge_at(s.team_id, statement_timestamp())
                                 = vf.away_id
                             AND s.source_provider_code <> 'matchforge_results'
                       )
                   ) AS has_a,
                   EXISTS (
                       SELECT 1 FROM snap_teams t WHERE t.competition_id = vf.competition_id
                   ) AS has_snap
            FROM vf
            LEFT JOIN sync_err se ON se.competition_id = vf.competition_id
        )
        SELECT
            COUNT(*) AS total_verified,
            COUNT(*) FILTER (WHERE has_h AND has_a) AS both_positions,
            COUNT(*) FILTER (WHERE has_h AND NOT has_a AND NOT is_cup_or_knockout) AS only_home,
            COUNT(*) FILTER (WHERE NOT has_h AND has_a AND NOT is_cup_or_knockout) AS only_away,
            COUNT(*) FILTER (
                WHERE NOT has_h AND NOT has_a AND has_snap AND NOT is_cup_or_knockout
            ) AS neither_with_snapshot,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a) AND has_snap AND NOT is_cup_or_knockout
            ) AS missing_despite_snapshot,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT has_snap
                  AND NOT is_cup_or_knockout
                  AND competition_type IN ('LEAGUE', 'UNKNOWN')
            ) AS no_snapshot_league,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT has_snap
                  AND is_cup_or_knockout
            ) AS cup_no_standings,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT is_cup_or_knockout
                  AND has_snap
                  AND last_error LIKE 'UNMAPPED_TEAM%%'
            ) AS unresolved_team_identity_with_snapshot,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT is_cup_or_knockout
                  AND has_snap
                  AND (last_error IS NULL OR (
                      last_error NOT LIKE 'UNMAPPED_TEAM%%'
                      AND last_error NOT LIKE 'AMBIGUOUS_IDENTITY%%'
                  ))
            ) AS missing_standings_row_valid_identity,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT is_cup_or_knockout
                  AND NOT has_snap
                  AND (
                      last_error IS NULL
                      OR last_error NOT IN ('NO_STANDINGS_FEED', 'NO_STANDINGS_EXPECTED')
                  )
            ) AS missing_or_stale_snapshot,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT is_cup_or_knockout
                  AND NOT has_snap
                  AND last_error = 'NO_STANDINGS_FEED'
            ) AS provider_feed_unavailable,
            COUNT(*) FILTER (
                WHERE NOT (has_h AND has_a)
                  AND NOT is_cup_or_knockout
                  AND last_error LIKE 'AMBIGUOUS_IDENTITY%%'
            ) AS ambiguous_identity
        FROM cov
        """,
        (knockout_re,),
    ).fetchone()

    team_cov_row = connection.execute(
        """
        WITH eligible_teams AS (
            SELECT DISTINCT f.competition_id,
                   football.product_team_merge_at(team_id, statement_timestamp()) AS team_id
            FROM football.product_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) AS sides(team_id)
            WHERE f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
              AND c.competition_type IN ('LEAGUE', 'UNKNOWN')
              AND lower(COALESCE(f.round_name, '')) !~ %s
        ),
        snap_teams AS (
            SELECT DISTINCT s.competition_id,
                   football.product_team_merge_at(e.team_id, statement_timestamp()) AS team_id
            FROM football.product_standings_snapshots s
            JOIN football.product_standings_snapshot_entries e ON e.snapshot_id = s.snapshot_id
            WHERE s.source_kind = 'PROVIDER_OBSERVED'
              AND s.validation_status = 'COMPLETE'
              AND s.source_provider_code <> 'matchforge_results'
              AND s.captured_at >= clock_timestamp() - interval '14 days'
        )
        SELECT COUNT(*) AS total_team_participations,
               COUNT(*) FILTER (
                   WHERE EXISTS (
                       SELECT 1 FROM snap_teams t
                       WHERE t.competition_id = et.competition_id AND t.team_id = et.team_id
                   ) OR EXISTS (
                       SELECT 1 FROM football.product_standings s
                       WHERE s.competition_id = et.competition_id
                         AND football.product_team_merge_at(s.team_id, statement_timestamp())
                             = et.team_id
                         AND s.source_provider_code <> 'matchforge_results'
                   )
               ) AS resolved_team_participations
        FROM eligible_teams et
        """,
        (knockout_re,),
    ).fetchone()

    drilldown_rows = connection.execute(
        """
        SELECT c.competition_id::text, c.name, c.country, c.continent, ss.last_error
        FROM football.product_provider_refresh_state ss
        JOIN football.product_competitions c
          ON ss.resource_name = %s || c.competition_id::text
        WHERE ss.provider_code = %s
          AND ss.last_error IS NOT NULL
          AND ss.last_error <> %s
        ORDER BY ss.last_error, c.continent, c.country, c.name
        """,
        (_STANDINGS_SYNC_PREFIX, SOCCERWAY_PROVIDER, _NO_FEED_ERROR),
    ).fetchall()

    incomplete_cov_rows = connection.execute(
        """
        WITH active_comps AS (
            SELECT DISTINCT c.competition_id, c.name, c.country, c.season_label
            FROM football.product_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            WHERE f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
              AND c.competition_type IN ('LEAGUE', 'UNKNOWN')
              AND lower(COALESCE(f.round_name, '')) !~ %s
        ),
        latest_snaps AS (
            SELECT DISTINCT ON (s.competition_id, s.stage, s.group_name)
                   s.competition_id, s.snapshot_id, s.source_provider_code,
                   s.captured_at, s.team_count
            FROM football.product_standings_snapshots s
            WHERE s.competition_id IN (SELECT competition_id FROM active_comps)
              AND s.source_kind = 'PROVIDER_OBSERVED'
              AND s.validation_status = 'COMPLETE'
              AND s.source_provider_code <> 'matchforge_results'
              AND s.captured_at >= clock_timestamp() - interval '14 days'
            ORDER BY s.competition_id, s.stage, s.group_name, s.captured_at DESC, s.snapshot_id DESC
        ),
        snap_teams AS (
            SELECT DISTINCT ls.competition_id,
                   football.product_team_merge_at(e.team_id, statement_timestamp()) AS team_id
            FROM latest_snaps ls
            JOIN football.product_standings_snapshot_entries e ON e.snapshot_id = ls.snapshot_id
        ),
        fixture_teams AS (
            SELECT DISTINCT f.competition_id,
                   football.product_team_merge_at(sides.team_id, statement_timestamp()) AS team_id
            FROM football.product_fixtures f
            CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) AS sides(team_id)
            WHERE f.competition_id IN (SELECT competition_id FROM active_comps)
              AND f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
              AND lower(COALESCE(f.round_name, '')) !~ %s
        ),
        comp_stats AS (
            SELECT ac.competition_id, ac.name, ac.country, ac.season_label,
                   (SELECT MAX(ls.captured_at) FROM latest_snaps ls
                    WHERE ls.competition_id = ac.competition_id) AS latest_snapshot_at,
                   (SELECT MIN(ls.source_provider_code) FROM latest_snaps ls
                    WHERE ls.competition_id = ac.competition_id) AS provider,
                   (SELECT COALESCE(SUM(ls.team_count), 0) FROM latest_snaps ls
                    WHERE ls.competition_id = ac.competition_id) AS snapshot_teams,
                   (SELECT COUNT(*) FROM fixture_teams ft
                    WHERE ft.competition_id = ac.competition_id) AS expected_teams,
                   (SELECT COUNT(*) FROM fixture_teams ft
                    WHERE ft.competition_id = ac.competition_id
                      AND NOT EXISTS (
                          SELECT 1 FROM snap_teams st
                          WHERE st.competition_id = ft.competition_id AND st.team_id = ft.team_id
                      )) AS missing_teams,
                   (SELECT ARRAY_AGG(pt.name ORDER BY pt.name)
                    FROM fixture_teams ft
                    JOIN football.product_teams pt ON pt.team_id = ft.team_id
                    WHERE ft.competition_id = ac.competition_id
                      AND NOT EXISTS (
                          SELECT 1 FROM snap_teams st
                          WHERE st.competition_id = ft.competition_id AND st.team_id = ft.team_id
                      )) AS missing_names,
                   (SELECT ARRAY_AGG(ft.team_id::text ORDER BY pt.name)
                    FROM fixture_teams ft
                    JOIN football.product_teams pt ON pt.team_id = ft.team_id
                    WHERE ft.competition_id = ac.competition_id
                      AND NOT EXISTS (
                          SELECT 1 FROM snap_teams st
                          WHERE st.competition_id = ft.competition_id AND st.team_id = ft.team_id
                      )) AS missing_ids,
                   (SELECT ss.last_error
                    FROM football.product_provider_refresh_state ss
                    WHERE ss.provider_code = %s
                      AND ss.resource_name = %s || ac.competition_id::text
                    LIMIT 1) AS last_error
            FROM active_comps ac
            WHERE EXISTS (
                SELECT 1 FROM latest_snaps ls WHERE ls.competition_id = ac.competition_id
            )
        )
        SELECT competition_id::text, name, country, season_label,
               expected_teams, snapshot_teams, missing_teams,
               COALESCE(missing_names[1:10], ARRAY[]::text[]),
               latest_snapshot_at, COALESCE(provider, ''),
               COALESCE(missing_ids[1:10], ARRAY[]::text[]),
               COALESCE(last_error, '')
        FROM comp_stats
        WHERE missing_teams > 0
        ORDER BY missing_teams DESC, country ASC, name ASC
        """,
        (knockout_re, knockout_re, SOCCERWAY_PROVIDER, _STANDINGS_SYNC_PREFIX),
    ).fetchall()

    round_mismatch_row = connection.execute(
        """
        SELECT COUNT(DISTINCT f.competition_id)
        FROM football.product_fixtures f
        WHERE f.kickoff_at >= clock_timestamp() - interval '1 day'
          AND f.kickoff_at <= clock_timestamp() + interval '14 days'
          AND f.identity_status = 'VERIFIED'
          AND f.round_name ~* '\\m(group|grupo|groupe|gruppe|girone|grp)\\s+[a-z0-9]+\\M'
          AND EXISTS (
              SELECT 1 FROM football.product_standings_snapshots s
              WHERE s.competition_id = f.competition_id
                AND s.source_kind = 'PROVIDER_OBSERVED'
                AND s.validation_status = 'COMPLETE'
                AND s.group_name = ''
          )
          AND NOT EXISTS (
              SELECT 1 FROM football.product_standings_snapshots s
              WHERE s.competition_id = f.competition_id
                AND s.source_kind = 'PROVIDER_OBSERVED'
                AND s.validation_status = 'COMPLETE'
                AND s.group_name <> ''
          )
        """
    ).fetchone()

    rejected_row = connection.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE validation_status = 'INCOMPLETE'),
            COUNT(*) FILTER (WHERE validation_status = 'INVALID')
        FROM football.product_standings_snapshots
        WHERE captured_at >= clock_timestamp() - interval '14 days'
          AND validation_status IN ('INCOMPLETE', 'INVALID')
        """
    ).fetchone()

    status_rows = connection.execute(
        """
        WITH active_all AS (
            SELECT DISTINCT c.competition_id, c.competition_type,
                   bool_and(lower(COALESCE(f.round_name, '')) ~ %s) AS all_knockout
            FROM football.product_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            WHERE f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
            GROUP BY c.competition_id, c.competition_type
        ),
        latest_snaps AS (
            SELECT DISTINCT ON (s.competition_id, s.stage, s.group_name)
                   s.competition_id, s.snapshot_id, s.captured_at
            FROM football.product_standings_snapshots s
            WHERE s.competition_id IN (SELECT competition_id FROM active_all)
              AND s.source_kind = 'PROVIDER_OBSERVED'
              AND s.validation_status = 'COMPLETE'
              AND s.source_provider_code <> 'matchforge_results'
              AND s.captured_at >= clock_timestamp() - interval '14 days'
            ORDER BY s.competition_id, s.stage, s.group_name, s.captured_at DESC, s.snapshot_id DESC
        ),
        snap_teams AS (
            SELECT DISTINCT ls.competition_id,
                   football.product_team_merge_at(e.team_id, statement_timestamp()) AS team_id
            FROM latest_snaps ls
            JOIN football.product_standings_snapshot_entries e ON e.snapshot_id = ls.snapshot_id
        ),
        fixture_teams AS (
            SELECT DISTINCT f.competition_id,
                   football.product_team_merge_at(sides.team_id, statement_timestamp()) AS team_id
            FROM football.product_fixtures f
            CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) AS sides(team_id)
            WHERE f.competition_id IN (SELECT competition_id FROM active_all)
              AND f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
              AND lower(COALESCE(f.round_name, '')) !~ %s
        ),
        classified AS (
            SELECT aa.competition_id,
                   CASE
                       WHEN aa.competition_type NOT IN ('LEAGUE', 'UNKNOWN') OR aa.all_knockout
                         OR ss.last_error = %s
                           THEN 'NOT_APPLICABLE'
                       WHEN EXISTS (
                           SELECT 1 FROM latest_snaps ls
                           WHERE ls.competition_id = aa.competition_id
                       ) THEN
                           CASE
                               WHEN EXISTS (
                                   SELECT 1 FROM fixture_teams ft
                                   WHERE ft.competition_id = aa.competition_id
                                     AND NOT EXISTS (
                                         SELECT 1 FROM snap_teams st
                                         WHERE st.competition_id = ft.competition_id
                                           AND st.team_id = ft.team_id
                                     )
                               ) THEN 'PARTIAL'
                               WHEN (
                                   SELECT MAX(ls.captured_at) FROM latest_snaps ls
                                   WHERE ls.competition_id = aa.competition_id
                               ) >= clock_timestamp() - interval '24 hours'
                                   THEN 'COMPLETE_CURRENT'
                               ELSE 'COMPLETE_STALE'
                           END
                       WHEN ss.last_error LIKE %s THEN 'UNMAPPED'
                       WHEN ss.last_error IS NOT NULL AND ss.last_error <> %s
                           THEN 'COLLECTION_FAILED'
                       ELSE 'UNAVAILABLE'
                   END AS status
            FROM active_all aa
            LEFT JOIN football.product_provider_refresh_state ss
              ON ss.provider_code = %s
             AND ss.resource_name = %s || aa.competition_id::text
        )
        SELECT status, COUNT(*)
        FROM classified
        GROUP BY status
        """,
        (
            knockout_re,
            knockout_re,
            _NO_STANDINGS_EXPECTED_STATUS,
            f"{_UNMAPPED_TEAM_ERROR}%",
            _NO_FEED_ERROR,
            SOCCERWAY_PROVIDER,
            _STANDINGS_SYNC_PREFIX,
        ),
    ).fetchall()

    by_continent: dict[str, dict[str, int]] = {}
    aggregate: dict[str, int] = {
        "total_mapped_competitions": 0,
        "with_stored_route": 0,
        "without_stored_route": 0,
        "with_observed_snapshot": 0,
        "with_observed_snapshot_and_error": 0,
        "fresh_within_24h": 0,
        "stale_over_24h": 0,
        "never_synced": 0,
        "no_standings_feed": 0,
        "incomplete_or_unmapped": 0,
        "unmapped_team": 0,
        "duplicate_data": 0,
        "ambiguous_identity": 0,
        "incomplete_table": 0,
        "parse_error": 0,
        "fetch_error": 0,
        "rate_limited": 0,
        "persistence_error": 0,
        "transient_failures": 0,
    }
    for row in totals:
        (
            continent,
            total_mapped,
            with_route,
            without_route,
            with_snap,
            with_snap_and_err,
            fresh_24h,
            stale_24h,
            never_synced,
            no_feed,
            incomplete,
            unmapped_team,
            duplicate_data,
            ambiguous_identity,
            incomplete_table,
            parse_error,
            fetch_error,
            rate_limited,
            persistence_error,
            transient,
        ) = row
        bucket = {
            "total_mapped": int(total_mapped),
            "with_route": int(with_route),
            "without_route": int(without_route),
            "with_observed_snapshot": int(with_snap),
            "with_observed_snapshot_and_error": int(with_snap_and_err),
            "fresh_within_24h": int(fresh_24h),
            "stale_over_24h": int(stale_24h),
            "never_synced": int(never_synced),
            "no_standings_feed": int(no_feed),
            "incomplete_or_unmapped": int(incomplete),
            "unmapped_team": int(unmapped_team),
            "duplicate_data": int(duplicate_data),
            "ambiguous_identity": int(ambiguous_identity),
            "incomplete_table": int(incomplete_table),
            "parse_error": int(parse_error),
            "fetch_error": int(fetch_error),
            "rate_limited": int(rate_limited),
            "persistence_error": int(persistence_error),
            "transient_failures": int(transient),
        }
        by_continent[str(continent)] = bucket
        aggregate["total_mapped_competitions"] += bucket["total_mapped"]
        aggregate["with_stored_route"] += bucket["with_route"]
        aggregate["without_stored_route"] += bucket["without_route"]
        aggregate["with_observed_snapshot"] += bucket["with_observed_snapshot"]
        aggregate["with_observed_snapshot_and_error"] += bucket["with_observed_snapshot_and_error"]
        aggregate["fresh_within_24h"] += bucket["fresh_within_24h"]
        aggregate["stale_over_24h"] += bucket["stale_over_24h"]
        aggregate["never_synced"] += bucket["never_synced"]
        aggregate["no_standings_feed"] += bucket["no_standings_feed"]
        aggregate["incomplete_or_unmapped"] += bucket["incomplete_or_unmapped"]
        aggregate["unmapped_team"] += bucket["unmapped_team"]
        aggregate["duplicate_data"] += bucket["duplicate_data"]
        aggregate["ambiguous_identity"] += bucket["ambiguous_identity"]
        aggregate["incomplete_table"] += bucket["incomplete_table"]
        aggregate["parse_error"] += bucket["parse_error"]
        aggregate["fetch_error"] += bucket["fetch_error"]
        aggregate["rate_limited"] += bucket["rate_limited"]
        aggregate["persistence_error"] += bucket["persistence_error"]
        aggregate["transient_failures"] += bucket["transient_failures"]

    fixture_coverage = (
        {
            "total_verified": int(fixture_row[0]),
            "both_positions": int(fixture_row[1]),
            "only_home": int(fixture_row[2]),
            "only_away": int(fixture_row[3]),
            "neither_with_snapshot": int(fixture_row[4]),
            "missing_despite_snapshot": int(fixture_row[5]),
            "no_snapshot_league": int(fixture_row[6]),
            "cup_no_standings": int(fixture_row[7]),
            "cup_or_knockout_not_applicable": int(fixture_row[7]),
            "unresolved_team_identity_with_snapshot": int(fixture_row[8]),
            "missing_standings_row_valid_identity": int(fixture_row[9]),
            "missing_or_stale_snapshot": int(fixture_row[10]),
            "provider_feed_unavailable": int(fixture_row[11]),
            "ambiguous_identity": int(fixture_row[12]),
        }
        if fixture_row is not None
        else {}
    )
    team_coverage = (
        {
            "total_team_participations": int(team_cov_row[0]),
            "resolved_team_participations": int(team_cov_row[1]),
            "unresolved_team_participations": int(team_cov_row[0]) - int(team_cov_row[1]),
        }
        if team_cov_row is not None
        else {}
    )

    return {
        **aggregate,
        "by_continent": by_continent,
        "observed_snapshots_by_provider": {
            str(prov): {"competitions": int(comps), "snapshots": int(snaps)}
            for prov, comps, snaps in provider_rows
        },
        "mapped_competitions_by_provider": {
            str(prov): int(comps) for prov, comps in mapped_by_provider_rows
        },
        "fixture_coverage": fixture_coverage,
        "team_coverage": team_coverage,
        "round_group_mismatch_count": int(round_mismatch_row[0]) if round_mismatch_row else 0,
        "rejected_snapshots_14d": {
            "incomplete": int(rejected_row[0]) if rejected_row and rejected_row[0] else 0,
            "invalid": int(rejected_row[1]) if rejected_row and rejected_row[1] else 0,
        },
        "status_breakdown": {str(status): int(cnt) for status, cnt in status_rows},
        "incomplete_coverage_competitions": [
            {
                "competition_id": str(cid),
                "name": str(name),
                "country": str(country),
                "season_label": str(season_label),
                "expected_teams": int(expected_teams),
                "snapshot_teams": int(snapshot_teams),
                "missing_teams": int(missing_teams),
                "missing_team_sample": list(missing_sample or []),
                "missing_team_ids": list(missing_ids or []),
                "last_error": str(last_err or ""),
                "status": "COLLECTION_FAILED" if last_err else "PARTIAL",
                "latest_snapshot_at": (
                    latest_at.isoformat() if hasattr(latest_at, "isoformat") else str(latest_at)
                ),
                "provider": str(provider),
            }
            for (
                cid,
                name,
                country,
                season_label,
                expected_teams,
                snapshot_teams,
                missing_teams,
                missing_sample,
                latest_at,
                provider,
                missing_ids,
                last_err,
            ) in incomplete_cov_rows
        ],
        "failing_competitions": [
            {
                "competition_id": str(cid),
                "name": str(name),
                "country": str(country),
                "continent": str(continent),
                "error": str(err),
            }
            for cid, name, country, continent, err in drilldown_rows
        ],
    }


_STANDINGS_PROVIDER_PRIORITY: tuple[str, ...] = (
    "soccerway",
    "api_football",
    "football_data_org",
)
_PERMANENT_PROVIDER_REJECTIONS = frozenset({_NO_FEED_ERROR, _NO_STANDINGS_EXPECTED_STATUS})


def _compute_provider_routing(
    available_providers: Sequence[str],
    provider_errors: Mapping[str, str],
    last_error: str,
) -> tuple[str | None, dict[str, str]]:
    """Select the best non-rejected standings provider and explain rejected ones."""
    rejected: dict[str, str] = {}
    for code in available_providers:
        if code not in _STANDINGS_PROVIDER_PRIORITY:
            rejected[code] = "NOT_STANDINGS_PROVIDER"
            continue
        err = provider_errors.get(code, "")
        if not err and code == SOCCERWAY_PROVIDER:
            err = last_error
        if err in _PERMANENT_PROVIDER_REJECTIONS or err.startswith(_AMBIGUOUS_IDENTITY_ERROR):
            rejected[code] = err

    recommended = next(
        (
            code
            for code in _STANDINGS_PROVIDER_PRIORITY
            if code in available_providers and code not in rejected
        ),
        None,
    )
    return recommended, rejected


def _due_providers_for_item(
    available_providers: Sequence[str],
    rejected_providers: Mapping[str, str],
    raw_next_attempts: Mapping[str, Any],
    now: datetime,
) -> list[str]:
    """Return eligible providers whose backoff window has elapsed."""
    due: list[str] = []
    for code in _STANDINGS_PROVIDER_PRIORITY:
        if code not in available_providers or code in rejected_providers:
            continue
        raw_next = raw_next_attempts.get(code)
        if raw_next is not None:
            try:
                next_dt = (
                    raw_next
                    if isinstance(raw_next, datetime)
                    else datetime.fromisoformat(str(raw_next).replace("Z", "+00:00"))
                )
                if next_dt > now:
                    continue
            except ValueError:
                pass
        due.append(code)
    return due


def _resolve_plan_action(
    available_providers: Sequence[str],
    recommended_provider: str | None,
    provider_errors: Mapping[str, str],
    last_error: str,
    raw_action: str,
) -> str:
    if available_providers and recommended_provider is None:
        if any(
            err.startswith(_AMBIGUOUS_IDENTITY_ERROR)
            for err in (*provider_errors.values(), last_error)
        ):
            return "WITHHELD_AMBIGUOUS"
        return "NO_PROVIDER_ROUTE"
    return raw_action


def plan_standings_recovery(
    connection: Connection[Any],
    *,
    limit: int | None = None,
    competition: str | None = None,
    due_only: bool = False,
) -> dict[str, Any]:
    """Build a read-only, cross-provider dry-run recovery inventory."""
    knockout_re = _KNOCKOUT_ROUND_RE
    filters = ["1=1"]
    filter_params: list[Any] = []
    if competition:
        filters.append("(c.name ILIKE %s OR c.competition_id::text = %s)")
        filter_params.extend([f"%{competition}%", competition])
    params: list[Any] = [
        knockout_re,
        knockout_re,
        _STANDINGS_SYNC_PREFIX,
        _STANDINGS_SYNC_PREFIX,
        _STANDINGS_SYNC_PREFIX,
        SOCCERWAY_PROVIDER,
        _STANDINGS_SYNC_PREFIX,
        *filter_params,
        _NO_STANDINGS_EXPECTED_STATUS,
        _NO_FEED_ERROR,
        _AMBIGUOUS_IDENTITY_ERROR,
        _NO_FEED_ERROR,
        _NO_FEED_ERROR,
    ]
    limit_sql = ""
    if limit is not None and not due_only:
        limit_sql = "LIMIT %s"
        params.append(limit)

    rows = connection.execute(
        f"""
        WITH active_comps AS (
            SELECT DISTINCT c.competition_id
            FROM football.product_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            WHERE f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
              AND c.competition_type IN ('LEAGUE', 'UNKNOWN')
              AND lower(COALESCE(f.round_name, '')) !~ %s
        ),
        latest_snaps AS (
            SELECT DISTINCT ON (s.competition_id, s.stage, s.group_name)
                   s.competition_id, s.snapshot_id, s.captured_at
            FROM football.product_standings_snapshots s
            WHERE s.source_kind = 'PROVIDER_OBSERVED'
              AND s.validation_status = 'COMPLETE'
              AND s.source_provider_code <> 'matchforge_results'
              AND s.captured_at >= clock_timestamp() - interval '14 days'
            ORDER BY s.competition_id, s.stage, s.group_name, s.captured_at DESC, s.snapshot_id DESC
        ),
        snap_teams AS (
            SELECT DISTINCT ls.competition_id,
                   football.product_team_merge_at(e.team_id, statement_timestamp()) AS team_id
            FROM latest_snaps ls
            JOIN football.product_standings_snapshot_entries e ON e.snapshot_id = ls.snapshot_id
        ),
        fixture_teams AS (
            SELECT DISTINCT f.competition_id,
                   football.product_team_merge_at(sides.team_id, statement_timestamp()) AS team_id
            FROM football.product_fixtures f
            CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) AS sides(team_id)
            WHERE f.competition_id IN (SELECT competition_id FROM active_comps)
              AND f.kickoff_at >= clock_timestamp() - interval '1 day'
              AND f.kickoff_at <= clock_timestamp() + interval '14 days'
              AND f.identity_status = 'VERIFIED'
              AND lower(COALESCE(f.round_name, '')) !~ %s
        ),
        provider_routes AS (
            SELECT DISTINCT
                football.product_competition_root(cpm.competition_id) AS competition_id,
                p.code AS provider_code
            FROM football.competition_provider_mappings cpm
            JOIN football.providers p ON p.id = cpm.provider_id
            WHERE cpm.valid_to IS NULL
              AND p.code IN ('soccerway', 'api_football', 'football_data_org', 'fotmob')
        ),
        provider_refresh_states AS (
            SELECT
                substring(rs.resource_name from length(%s) + 1)::uuid AS competition_id,
                jsonb_object_agg(rs.provider_code, rs.last_error)
                    FILTER (WHERE rs.last_error IS NOT NULL AND rs.last_error <> '')
                    AS provider_errors,
                jsonb_object_agg(rs.provider_code, rs.next_attempt_at)
                    FILTER (WHERE rs.next_attempt_at IS NOT NULL)
                    AS provider_next_attempts
            FROM football.product_provider_refresh_state rs
            WHERE rs.provider_code IN ('soccerway', 'api_football', 'football_data_org')
              AND rs.resource_name LIKE %s || '%%'
              AND substring(rs.resource_name from length(%s) + 1) ~
                  '^[0-9a-fA-F]{{8}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{12}}$'
            GROUP BY 1
        ),
        rejected_14d AS (
            SELECT s.competition_id, COUNT(*) AS rejected_count
            FROM football.product_standings_snapshots s
            WHERE s.validation_status IN ('INCOMPLETE', 'INVALID')
              AND s.captured_at >= clock_timestamp() - interval '14 days'
            GROUP BY s.competition_id
        ),
        candidates AS (
            SELECT DISTINCT
                c.competition_id,
                c.name,
                c.country,
                c.season_label,
                ss.last_error,
                ss.last_attempt_at,
                ss.last_success_at,
                COALESCE(ss.failed_requests, 0) AS failed_requests,
                (SELECT COUNT(*) FROM fixture_teams ft
                 WHERE ft.competition_id = c.competition_id
                   AND NOT EXISTS (
                       SELECT 1 FROM snap_teams st
                       WHERE st.competition_id = ft.competition_id AND st.team_id = ft.team_id
                   )) AS missing_teams,
                (SELECT MAX(ls.captured_at) FROM latest_snaps ls
                 WHERE ls.competition_id = c.competition_id) AS latest_snap_at,
                (ac.competition_id IS NOT NULL) AS is_active,
                COALESCE(
                    (SELECT array_agg(DISTINCT pr.provider_code ORDER BY pr.provider_code)
                     FROM provider_routes pr
                     WHERE pr.competition_id = c.competition_id),
                    ARRAY[]::text[]
                ) AS available_providers,
                COALESCE(r14.rejected_count, 0) AS rejected_snapshots_14d,
                COALESCE(prs.provider_errors, '{{}}'::jsonb) AS provider_errors,
                COALESCE(prs.provider_next_attempts, '{{}}'::jsonb) AS provider_next_attempts
            FROM football.product_competitions c
            LEFT JOIN active_comps ac ON ac.competition_id = c.competition_id
            LEFT JOIN football.product_provider_refresh_state ss
              ON ss.provider_code = %s
             AND ss.resource_name = %s || c.competition_id::text
            LEFT JOIN provider_refresh_states prs ON prs.competition_id = c.competition_id
            LEFT JOIN rejected_14d r14 ON r14.competition_id = c.competition_id
            WHERE (
                ac.competition_id IS NOT NULL
                OR EXISTS (
                    SELECT 1 FROM provider_routes pr WHERE pr.competition_id = c.competition_id
                )
            )
              AND {" AND ".join(filters)}
              AND COALESCE(ss.last_error, '') <> %s
        )
        SELECT competition_id::text, name, country, season_label,
               COALESCE(last_error, '') AS last_error,
               last_attempt_at, last_success_at, failed_requests, missing_teams,
               CASE
                   WHEN last_error IS NOT NULL AND last_error <> '' AND last_error <> %s
                       THEN 'ERROR_RETRY'
                   WHEN missing_teams > 0 THEN 'INCOMPLETE_COVERAGE'
                   WHEN is_active
                    AND latest_snap_at IS NULL
                    AND cardinality(available_providers) = 0
                       THEN 'NO_PROVIDER_ROUTE'
                   WHEN is_active AND latest_snap_at IS NULL THEN 'MISSING_SNAPSHOT'
                   WHEN is_active AND latest_snap_at < clock_timestamp() - interval '24 hours'
                       THEN 'STALE_SNAPSHOT'
                   ELSE 'OK'
               END AS reason,
               available_providers,
               rejected_snapshots_14d,
               CASE
                   WHEN COALESCE(last_error, '') LIKE %s || '%%' THEN 'WITHHELD_AMBIGUOUS'
                   WHEN cardinality(available_providers) = 0 THEN 'NO_PROVIDER_ROUTE'
                   ELSE 'RECOVER'
               END AS action,
               provider_errors,
               provider_next_attempts,
               latest_snap_at
        FROM candidates
        WHERE (last_error IS NOT NULL AND last_error <> '' AND last_error <> %s)
           OR (
               last_error = %s
               AND latest_snap_at IS NULL
               AND available_providers && ARRAY['api_football', 'football_data_org']::text[]
           )
           OR missing_teams > 0
           OR (
               is_active
               AND (
                   latest_snap_at IS NULL
                   OR latest_snap_at < clock_timestamp() - interval '24 hours'
               )
           )
        ORDER BY is_active DESC, missing_teams DESC, failed_requests DESC, country ASC, name ASC
        {limit_sql}
        """,
        params,
    ).fetchall()

    now = datetime.now(UTC)
    items = []
    for row in rows:
        (
            cid,
            name,
            country,
            season_label,
            last_error,
            last_attempt,
            last_success,
            failed_requests,
            missing_teams,
            reason,
        ) = row[:10]
        available_providers = list(row[10]) if len(row) > 10 and row[10] is not None else []
        rejected_14d = int(row[11]) if len(row) > 11 and row[11] is not None else 0
        raw_action = str(row[12]) if len(row) > 12 and row[12] is not None else str(reason)
        raw_provider_errors = row[13] if len(row) > 13 and isinstance(row[13], Mapping) else {}
        provider_errors = {str(k): str(v) for k, v in raw_provider_errors.items()}
        raw_next_attempts = row[14] if len(row) > 14 and isinstance(row[14], Mapping) else {}
        latest_snap_at = row[15] if len(row) > 15 else None
        recommended_provider, rejected_providers = _compute_provider_routing(
            available_providers, provider_errors, str(last_error)
        )
        action = _resolve_plan_action(
            available_providers,
            recommended_provider,
            provider_errors,
            str(last_error),
            raw_action,
        )

        if due_only:
            if (
                latest_snap_at is not None
                and int(missing_teams) == 0
                and latest_snap_at >= now - timedelta(hours=24)
            ):
                continue
            if action != "RECOVER":
                continue
            due_providers = _due_providers_for_item(
                available_providers, rejected_providers, raw_next_attempts, now
            )
            if not due_providers:
                continue
            recommended_provider = due_providers[0]

        items.append(
            {
                "competition_id": str(cid),
                "name": str(name),
                "country": str(country),
                "season_label": str(season_label),
                "reason": str(reason),
                "action": action,
                "last_error": str(last_error),
                "last_attempt_at": last_attempt.isoformat()
                if hasattr(last_attempt, "isoformat")
                else None,
                "last_success_at": last_success.isoformat()
                if hasattr(last_success, "isoformat")
                else None,
                "failed_requests": int(failed_requests),
                "missing_teams": int(missing_teams),
                "available_providers": available_providers,
                "rejected_snapshots_14d": rejected_14d,
                "recommended_provider": recommended_provider,
                "rejected_providers": rejected_providers,
            }
        )
        if due_only and limit is not None and len(items) >= limit:
            break
    return {"dry_run": True, "total_candidates": len(items), "items": items}


def _lookup_provider_competition_id(
    connection: Connection[Any], competition_id: UUID, provider_code: str
) -> str | None:
    row = connection.execute(
        """
        SELECT cpm.provider_competition_id
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        WHERE p.code = %s
          AND cpm.valid_to IS NULL
          AND football.product_competition_root(cpm.competition_id) = %s
        ORDER BY cpm.valid_from DESC
        LIMIT 1
        """,
        (provider_code, competition_id),
    ).fetchone()
    if row is None or not row[0]:
        return None
    return str(row[0])


def _season_year_for_recovery(season_label: str, now: datetime) -> int:
    head = str(season_label or "").strip()[:4]
    return int(head) if len(head) == 4 and head.isdecimal() else now.year


def _record_cross_provider_checkpoint(
    connection: Connection[Any],
    competition_id: UUID,
    provider_code: str,
    *,
    succeeded: bool,
    error: str | None,
) -> None:
    now = datetime.now(UTC)
    interval = (
        _ACTIVE_REFRESH_INTERVAL
        if succeeded
        else (_NO_FEED_RECHECK_INTERVAL if error == _NO_FEED_ERROR else _backoff_interval(1))
    )
    with connection.transaction():
        _record_sync_checkpoint(
            connection,
            competition_id,
            observed_at=now,
            next_attempt_at=now + interval,
            succeeded=succeeded,
            error=error,
            reset_failures=succeeded or error == _NO_FEED_ERROR,
            provider_code=provider_code,
        )


def _recover_via_soccerway(
    connection: Connection[Any],
    client: SoccerwayClient,
    comp_id: UUID,
    comp_name: str,
    season_label: str,
) -> tuple[str, str | None]:
    route_rows = connection.execute(
        """
        SELECT DISTINCT
            split_part(
                substring(rt.resource_name from length('competition-route:') + 1), ':', 2
            ) AS route,
            COALESCE(c.competition_type, 'UNKNOWN') AS comp_type,
            COALESCE(ss.failed_requests, 0) AS failed_requests
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        JOIN football.product_competitions c
          ON c.competition_id = football.product_competition_root(cpm.competition_id)
        JOIN football.product_provider_refresh_state rt
          ON rt.provider_code = %s
         AND rt.resource_name LIKE 'competition-route:' || cpm.provider_competition_id || ':%%'
        LEFT JOIN football.product_provider_refresh_state ss
          ON ss.provider_code = %s
         AND ss.resource_name = %s || c.competition_id::text
        WHERE p.code = %s
          AND cpm.valid_to IS NULL
          AND c.competition_id = %s
        """,
        (
            SOCCERWAY_PROVIDER,
            SOCCERWAY_PROVIDER,
            _STANDINGS_SYNC_PREFIX,
            SOCCERWAY_PROVIDER,
            comp_id,
        ),
    ).fetchall()
    routes = [str(r[0]) for r in route_rows if r[0]]
    if not routes:
        return "no_route", _NO_FEED_ERROR
    comp_type = str(route_rows[0][1] or "UNKNOWN")
    failed_requests = int(route_rows[0][2] or 0)
    sw_summary: dict[str, Any] = {
        "competitions_updated": 0,
        "tables_persisted": 0,
        "tables_skipped": 0,
        "synthetic_tables_skipped": 0,
        "no_standings_feed": 0,
        "no_standings_expected": 0,
        "incomplete_or_unmapped": 0,
        "unmapped_team": 0,
        "duplicate_data": 0,
        "ambiguous_identity": 0,
        "incomplete_table": 0,
        "parse_error": 0,
        "fetch_error": 0,
        "rate_limited": 0,
        "persistence_error": 0,
        "transient_failures": 0,
        "latest_updated": 0,
        "errors": [],
    }
    ok = _sync_one_competition(
        connection,
        client,
        comp_id=comp_id,
        comp_name=comp_name,
        season_label=season_label,
        routes=routes,
        is_active=True,
        failed_requests=failed_requests,
        summary=sw_summary,
        comp_type=comp_type,
    )
    if ok:
        return "recovered", None
    if sw_summary["no_standings_feed"] > 0 or sw_summary["no_standings_expected"] > 0:
        return "unavailable", _NO_FEED_ERROR
    if sw_summary["ambiguous_identity"] > 0:
        return "withheld", _AMBIGUOUS_IDENTITY_ERROR
    if sw_summary["incomplete_table"] > 0 or sw_summary["unmapped_team"] > 0:
        return "rejected", "; ".join(sw_summary["errors"]) or _INCOMPLETE_TABLE_ERROR
    return "failed", "; ".join(sw_summary["errors"]) or _FETCH_ERROR


def _build_product_sync_for_recovery(
    connection: Connection[Any],
    *,
    api_football_client: Any | None,
    football_data_client: Any | None,
    data_root: Path | None,
) -> Any:
    from football.product.api_football import ApiFootballClient
    from football.product.sync import ProductSync

    af_client = (
        api_football_client
        if api_football_client is not None
        else ApiFootballClient("unused-when-fallback-only")
    )
    root = data_root or Path("data")
    return ProductSync(
        connection,
        af_client,
        root,
        root / "model.json",
        football_data_client,
    )


def _recover_via_api_football(
    connection: Connection[Any],
    client: Any,
    comp_id: UUID,
    season_label: str,
    *,
    data_root: Path | None,
) -> tuple[str, str | None]:
    raw_league_id = _lookup_provider_competition_id(connection, comp_id, "api_football")
    if raw_league_id is None or not raw_league_id.isdecimal():
        return "no_route", _NO_FEED_ERROR
    now = datetime.now(UTC)
    season = _season_year_for_recovery(season_label, now)
    league_id = int(raw_league_id)
    response = client.standings(league_id, season)
    if not getattr(response, "rows", None):
        _record_cross_provider_checkpoint(
            connection, comp_id, "api_football", succeeded=False, error=_NO_FEED_ERROR
        )
        return "unavailable", _NO_FEED_ERROR
    sync = _build_product_sync_for_recovery(
        connection, api_football_client=client, football_data_client=None, data_root=data_root
    )
    with connection.transaction():
        snap_id = sync._record_response(f"standings-{league_id}-{season}", response)
        stored = sync._store_standings(response.rows, snap_id, response.fetched_at)
    if stored > 0:
        _record_cross_provider_checkpoint(
            connection, comp_id, "api_football", succeeded=True, error=None
        )
        return "recovered", None
    _record_cross_provider_checkpoint(
        connection, comp_id, "api_football", succeeded=False, error=_INCOMPLETE_TABLE_ERROR
    )
    return "rejected", _INCOMPLETE_TABLE_ERROR


def _recover_via_football_data_org(
    connection: Connection[Any],
    client: Any,
    comp_id: UUID,
    season_label: str,
    *,
    data_root: Path | None,
) -> tuple[str, str | None]:
    fd_code = _lookup_provider_competition_id(connection, comp_id, "football_data_org")
    if fd_code is None:
        return "no_route", _NO_FEED_ERROR
    now = datetime.now(UTC)
    season = _season_year_for_recovery(season_label, now)
    response = client.standings(fd_code, season)
    if not getattr(response, "rows", None):
        _record_cross_provider_checkpoint(
            connection, comp_id, "football_data_org", succeeded=False, error=_NO_FEED_ERROR
        )
        return "unavailable", _NO_FEED_ERROR
    sync = _build_product_sync_for_recovery(
        connection, api_football_client=None, football_data_client=client, data_root=data_root
    )
    with connection.transaction():
        snap_id = sync._record_fallback_response(f"standings-{fd_code}-{season}", response)
        stored = sync._store_fallback_standings(
            response.rows, comp_id, snap_id, response.fetched_at, season_label=str(season)
        )
    if stored > 0:
        _record_cross_provider_checkpoint(
            connection, comp_id, "football_data_org", succeeded=True, error=None
        )
        return "recovered", None
    _record_cross_provider_checkpoint(
        connection, comp_id, "football_data_org", succeeded=False, error=_INCOMPLETE_TABLE_ERROR
    )
    return "rejected", _INCOMPLETE_TABLE_ERROR


def _attempt_provider_recovery(
    connection: Connection[Any],
    provider_code: str,
    client: Any,
    comp_id: UUID,
    comp_name: str,
    season_label: str,
    *,
    data_root: Path | None,
) -> tuple[str, str | None]:
    try:
        if provider_code == "soccerway":
            return _recover_via_soccerway(
                connection,
                cast(SoccerwayClient, client),
                comp_id,
                comp_name,
                season_label,
            )
        if provider_code == "api_football":
            return _recover_via_api_football(
                connection, client, comp_id, season_label, data_root=data_root
            )
        return _recover_via_football_data_org(
            connection, client, comp_id, season_label, data_root=data_root
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            connection.rollback()
        short = f"{_FETCH_ERROR}: {type(exc).__name__}: {exc}"[:300]
        with contextlib.suppress(Exception):
            _record_cross_provider_checkpoint(
                connection, comp_id, provider_code, succeeded=False, error=short
            )
        return "failed", short


def _eligible_recovery_providers(item: Mapping[str, Any], clients: Mapping[str, Any]) -> list[str]:
    available = [str(p) for p in item.get("available_providers", ())]
    rejected_map = cast(dict[str, str], item.get("rejected_providers", {}))
    recommended = item.get("recommended_provider")
    candidates: list[str] = []
    if isinstance(recommended, str) and recommended in available:
        candidates.append(recommended)
    for code in _STANDINGS_PROVIDER_PRIORITY:
        if code in available and code not in rejected_map and code not in candidates:
            candidates.append(code)
    return [code for code in candidates if clients.get(code) is not None]


def _recover_one_competition(
    connection: Connection[Any],
    item: Mapping[str, Any],
    clients: Mapping[str, Any],
    summary: dict[str, Any],
    *,
    data_root: Path | None,
) -> None:
    comp_id = UUID(str(item["competition_id"]))
    comp_name = str(item["name"])
    season_label = str(item["season_label"])
    action = str(item["action"])
    if action in {"WITHHELD_AMBIGUOUS", "NO_PROVIDER_ROUTE"}:
        key = "withheld_ambiguous" if action == "WITHHELD_AMBIGUOUS" else "no_provider_route"
        summary[key] += 1
        summary["results"].append(
            {"competition_id": str(comp_id), "name": comp_name, "outcome": key}
        )
        return

    eligible = _eligible_recovery_providers(item, clients)
    if not eligible:
        summary["no_provider_route"] += 1
        summary["results"].append(
            {"competition_id": str(comp_id), "name": comp_name, "outcome": "no_configured_client"}
        )
        return

    summary["attempted"] += 1
    final_outcome = "unavailable"
    used_provider: str | None = None
    last_detail: str | None = None
    for provider_code in eligible:
        outcome, detail = _attempt_provider_recovery(
            connection,
            provider_code,
            clients[provider_code],
            comp_id,
            comp_name,
            season_label,
            data_root=data_root,
        )
        used_provider, last_detail = provider_code, detail
        if outcome == "recovered":
            final_outcome = "recovered"
            break
        if outcome == "withheld":
            final_outcome = "withheld_ambiguous"
            break
        if outcome == "rejected":
            final_outcome = "rejected"
        elif outcome == "failed" and final_outcome != "rejected":
            final_outcome = "failed"

    if final_outcome == "recovered" and used_provider is not None:
        summary["recovered"] += 1
        by_prov = cast(dict[str, int], summary["by_provider"])
        by_prov[used_provider] = by_prov.get(used_provider, 0) + 1
    else:
        summary[final_outcome] += 1
    summary["results"].append(
        {
            "competition_id": str(comp_id),
            "name": comp_name,
            "provider": used_provider,
            "outcome": final_outcome,
            "detail": last_detail,
        }
    )


def recover_standings(
    connection: Connection[Any],
    *,
    soccerway_client: SoccerwayClient | None = None,
    api_football_client: Any | None = None,
    football_data_client: Any | None = None,
    data_root: Path | None = None,
    limit: int | None = 25,
    competition: str | None = None,
    delay_seconds: float = 0.0,
) -> dict[str, Any]:
    """Execute bounded cross-provider standings recovery using plan_standings_recovery."""
    plan = plan_standings_recovery(connection, limit=limit, competition=competition, due_only=True)
    items = cast(list[dict[str, Any]], plan.get("items", []))
    summary: dict[str, Any] = {
        "planned": len(items),
        "attempted": 0,
        "recovered": 0,
        "rejected": 0,
        "withheld_ambiguous": 0,
        "no_provider_route": 0,
        "unavailable": 0,
        "failed": 0,
        "by_provider": {},
        "results": [],
    }
    clients: dict[str, Any] = {
        "soccerway": soccerway_client,
        "api_football": api_football_client,
        "football_data_org": football_data_client,
    }
    for idx, item in enumerate(items):
        if idx > 0 and delay_seconds > 0:
            time.sleep(delay_seconds)
        _recover_one_competition(connection, item, clients, summary, data_root=data_root)
    return summary
