"""Maximum FotMob match enrichment, completeness profiling, and detail recovery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection

from football.identity.names import fold
from football.product.domain import stable_id
from football.product.enrichment_materialization import (
    _provider_id,
    materialize_lineup_payload,
)
from football.product.live_resources import normalize_events, normalize_statistics
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import _fotmob_resources
from football.providers.base import ProviderFetchError
from football.providers.fotmob import (
    FotmobAccessError,
    FotmobClient,
    FotmobPayloadError,
    FotmobResponse,
)

_ENRICHMENT_CATEGORIES = (
    "match_info",
    "statistics",
    "events",
    "shots",
    "lineups",
    "player_stats",
    "momentum",
    "h2h",
)

_PERIOD_MAP = {
    "all": "FULL_MATCH",
    "firsthalf": "FIRST_HALF",
    "secondhalf": "SECOND_HALF",
}


def _stat_number(value: Any) -> int | float | None:
    """Parse numeric stat preserving legitimate 0 and never coercing None/missing to 0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        text = value.strip().rstrip("%")
        if not text:
            return None
        try:
            return int(text) if text.isdigit() else float(text)
        except ValueError:
            return None
    return None


def _as_map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _extract_one_period(period_body: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    groups = period_body.get("stats")
    if not isinstance(groups, list):
        return {}
    period_metrics: dict[str, dict[str, Any]] = {}
    for group in groups:
        items = group.get("stats") if isinstance(group, Mapping) else None
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            key, vals = item.get("key"), item.get("stats")
            if not isinstance(key, str) or not isinstance(vals, list) or len(vals) < 2:
                continue
            home_val, away_val = _stat_number(vals[0]), _stat_number(vals[1])
            if home_val is not None or away_val is not None:
                period_metrics[key] = {
                    "home": home_val,
                    "away": away_val,
                    "title": item.get("title"),
                }
    return period_metrics


def _extract_period_stats(stats_node: Any) -> dict[str, dict[str, dict[str, Any]]]:
    """Extract all period-specific and cumulative FotMob statistics without dropping zeros."""
    periods = _as_map(_as_map(stats_node).get("Periods"))
    extracted: dict[str, dict[str, dict[str, Any]]] = {}
    for raw_period, period_body in periods.items():
        if not isinstance(period_body, Mapping):
            continue
        period_key = _PERIOD_MAP.get(str(raw_period).lower(), str(raw_period).upper())
        metrics = _extract_one_period(period_body)
        if metrics:
            extracted[period_key] = metrics
    return extracted


def _extract_match_info(data: Mapping[str, Any]) -> dict[str, Any]:
    """Extract stadium, referee, attendance, weather, and period scores."""
    general = _as_map(data.get("general"))
    header = _as_map(data.get("header"))
    content = _as_map(data.get("content"))
    facts = _as_map(content.get("matchFacts"))
    info_box = _as_map(facts.get("infoBox"))
    status = _as_map(header.get("status"))
    stadium = _as_map(info_box.get("Stadium"))
    referee = _as_map(info_box.get("Referee"))
    return {
        "venue": stadium.get("name"),
        "city": stadium.get("city"),
        "country": stadium.get("country"),
        "referee": referee.get("text"),
        "attendance": info_box.get("Attendance"),
        "weather": content.get("weather"),
        "half_time_score": status.get("halfTimeScore"),
        "score_str": status.get("scoreStr"),
        "league_id": general.get("leagueId"),
        "parent_league_id": general.get("parentLeagueId"),
        "league_round": general.get("leagueRoundName"),
        "season": general.get("parentLeagueSeason") or general.get("seasonName"),
    }


def _category_status(present: bool, match_status: str) -> str:
    if present:
        return "AVAILABLE_ACQUIRED"
    if match_status in {"SCHEDULED", "POSTPONED"}:
        return "AWAITING_PUBLICATION"
    if match_status in {"FINISHED", "LIVE", "HALF_TIME"}:
        return "NOT_PROVIDED"
    return "UNKNOWN"


def extract_fotmob_enrichment(
    data: Mapping[str, Any], *, match_status: str = "FINISHED"
) -> dict[str, Any]:
    """Extract all available FotMob match enrichment categories and completeness profile."""
    content = _as_map(data.get("content"))
    match_info = _extract_match_info(data)
    stats = _extract_period_stats(content.get("stats"))
    facts = _as_map(content.get("matchFacts"))
    events_obj = _as_map(facts.get("events"))
    events = events_obj.get("events") if isinstance(events_obj.get("events"), list) else []
    shotmap = _as_map(content.get("shotmap"))
    shots = shotmap.get("shots") if isinstance(shotmap.get("shots"), list) else []
    lineup = _as_map(content.get("lineup"))
    player_stats = _as_map(content.get("playerStats"))
    momentum = _as_map(content.get("momentum"))
    h2h = _as_map(content.get("h2h"))

    presence = {
        "match_info": bool(
            match_info.get("venue") or match_info.get("referee") or match_info.get("score_str")
        ),
        "statistics": bool(stats),
        "events": bool(events),
        "shots": bool(shots),
        "lineups": bool(lineup.get("homeTeam") or lineup.get("awayTeam") or lineup.get("home")),
        "player_stats": bool(player_stats),
        "momentum": bool(momentum),
        "h2h": bool(h2h),
    }
    categories = {
        cat: _category_status(presence[cat], match_status) for cat in _ENRICHMENT_CATEGORIES
    }
    acquired = sum(1 for v in categories.values() if v == "AVAILABLE_ACQUIRED")
    known_available = sum(
        1 for v in categories.values() if v in {"AVAILABLE_ACQUIRED", "AVAILABLE_UNACQUIRED"}
    )
    completeness_pct = (
        round((acquired / known_available) * 100.0, 2) if known_available > 0 else None
    )
    return {
        "match_info": match_info,
        "statistics": stats,
        "events": events,
        "shots": shots,
        "lineup": lineup,
        "player_stats": dict(player_stats),
        "contextual": {"table": content.get("table"), "teamForm": facts.get("teamForm")},
        "completeness": {
            "categories": categories,
            "acquired_count": acquired,
            "known_available_count": known_available,
            "completeness_pct": completeness_pct,
        },
    }


def mapped_fotmob_players(
    connection: Connection[Any], native_ids: Sequence[str], kickoff_at: datetime
) -> dict[str, str]:
    """Resolve FotMob native player IDs to canonical player UUIDs at ``kickoff_at``."""
    ids = sorted({str(pid) for pid in native_ids if str(pid).strip()})
    if not ids:
        return {}
    rows = connection.execute(
        """SELECT m.provider_player_id, min(m.player_id::text)
           FROM football.player_provider_mappings m
           JOIN football.providers p ON p.id = m.provider_id AND p.code = 'fotmob'
           WHERE m.provider_player_id = ANY(%s) AND m.mapping_confidence = 1
             AND m.mapping_method IN ('explicit_crosswalk', 'manual', 'deterministic')
             AND (m.valid_from IS NULL OR m.valid_from <= %s)
             AND (m.valid_to IS NULL OR m.valid_to > %s)
           GROUP BY m.provider_player_id
           HAVING count(DISTINCT m.player_id) = 1""",
        (ids, kickoff_at, kickoff_at),
    ).fetchall()
    return {str(r[0]): str(r[1]) for r in rows}


def _player_stats_with_canonical(
    player_stats: Mapping[str, Any], canonical_players: Mapping[str, str]
) -> dict[str, Any]:
    enriched: dict[str, Any] = {}
    for pid, entry in player_stats.items():
        if isinstance(entry, Mapping):
            enriched[str(pid)] = {
                **entry,
                "canonical_player_id": canonical_players.get(str(pid)),
            }
    return enriched


def _record_refresh_state(
    connection: Connection[Any],
    native_id: str,
    *,
    success: bool,
    error: str | None = None,
) -> None:
    next_at = (
        datetime.now(UTC) + timedelta(days=7) if success else datetime.now(UTC) + timedelta(hours=2)
    )
    connection.execute(
        """INSERT INTO football.product_provider_refresh_state
           (provider_code, resource_name, last_attempt_at, last_success_at,
            next_attempt_at, failed_requests, last_error)
           VALUES ('fotmob', %s, clock_timestamp(),
                   CASE WHEN %s THEN clock_timestamp() ELSE NULL END,
                   %s, CASE WHEN %s THEN 0 ELSE 1 END, %s)
           ON CONFLICT (provider_code, resource_name) DO UPDATE
           SET last_attempt_at = clock_timestamp(),
               last_success_at = CASE WHEN %s THEN clock_timestamp()
                   ELSE football.product_provider_refresh_state.last_success_at END,
               next_attempt_at = EXCLUDED.next_attempt_at,
               failed_requests = CASE WHEN %s THEN 0
                   ELSE football.product_provider_refresh_state.failed_requests + 1 END,
               last_error = EXCLUDED.last_error""",
        (
            f"rich-match:{native_id}",
            success,
            next_at,
            success,
            error,
            success,
            success,
        ),
    )


def _materialize_lineups_if_present(
    sync: OperationalProviderSync,
    fixture_id: UUID,
    kickoff_at: datetime,
    payload: Any,
    response: FotmobResponse,
    snapshot: UUID,
) -> None:
    if not isinstance(payload, Mapping):
        return
    provider_id = _provider_id(sync.connection, "fotmob")
    fixture_row = sync.connection.execute(
        "SELECT home_team_id, away_team_id FROM football.product_effective_fixtures"
        " WHERE fixture_id = %s",
        (fixture_id,),
    ).fetchone()
    if provider_id is not None and fixture_row is not None:
        materialize_lineup_payload(
            sync.connection,
            provider_code="fotmob",
            provider_id=provider_id,
            fixture_id=fixture_id,
            home_team_id=fixture_row[0],
            away_team_id=fixture_row[1],
            kickoff_at=kickoff_at,
            payload=payload,
            observed_at=response.fetched_at,
            known_at=response.fetched_at,
            snapshot_id=snapshot,
            checksum=response.sha256,
        )


def enrich_fotmob_fixture(
    sync: OperationalProviderSync,
    client: FotmobClient,
    fixture_id: UUID,
    native_id: str,
    kickoff_at: datetime,
    *,
    match_status: str = "FINISHED",
    home_provider_team_id: str = "",
    away_provider_team_id: str = "",
    is_post_match: bool = True,
) -> dict[str, Any]:
    """Fetch a FotMob match page once and persist all enrichment categories."""
    response: FotmobResponse = client.match_details(native_id)
    if not isinstance(response.data, Mapping):
        raise FotmobPayloadError("FotMob match_details response was not an object")
    snapshot = sync._record_response(f"match-{native_id}-details", response)
    enrichment = extract_fotmob_enrichment(response.data, match_status=match_status)
    canonical_players = mapped_fotmob_players(
        sync.connection, list(enrichment["player_stats"].keys()), kickoff_at
    )
    eligibility = "INELIGIBLE_POST_MATCH" if is_post_match else "ELIGIBLE"
    resources = _fotmob_resources(response.data)
    if "MATCH_DETAILS" in resources and isinstance(resources["MATCH_DETAILS"], Mapping):
        resources["MATCH_DETAILS"] = {
            **resources["MATCH_DETAILS"],
            "match_info": enrichment["match_info"],
            "contextual": enrichment["contextual"],
            "completeness_profile": enrichment["completeness"],
        }
    if enrichment["player_stats"]:
        resources["PLAYER_RATINGS"] = {
            "players": _player_stats_with_canonical(enrichment["player_stats"], canonical_players)
        }
    stored = 0
    for rtype, payload in resources.items():
        try:
            with sync.connection.transaction():
                sync._store_resource(
                    native_id,
                    fixture_id,
                    rtype,
                    payload,
                    response,
                    snapshot,
                    eligibility=eligibility,
                )
                if rtype == "EVENTS" and home_provider_team_id and away_provider_team_id:
                    norm_ev = normalize_events(
                        "fotmob",
                        native_id,
                        payload,
                        home_provider_team_id=home_provider_team_id,
                        away_provider_team_id=away_provider_team_id,
                    )
                    sync._store_resource(
                        native_id,
                        fixture_id,
                        "NORMALIZED_EVENTS",
                        norm_ev,
                        response,
                        snapshot,
                        eligibility=eligibility,
                    )
                elif rtype == "STATISTICS":
                    norm_st = normalize_statistics("fotmob", payload)
                    sync._store_resource(
                        native_id,
                        fixture_id,
                        "NORMALIZED_STATISTICS",
                        norm_st,
                        response,
                        snapshot,
                        eligibility=eligibility,
                    )
                elif rtype == "LINEUPS":
                    _materialize_lineups_if_present(
                        sync, fixture_id, kickoff_at, payload, response, snapshot
                    )
            stored += 1
        except (TypeError, ValueError, KeyError, AttributeError, psycopg.DataError):
            continue
    if isinstance(response.data, Mapping):
        with sync.connection.transaction():
            persist_fotmob_coach_observations(
                sync, fixture_id, kickoff_at, response.data, response, snapshot
            )
    _record_refresh_state(sync.connection, native_id, success=stored > 0)
    sync.connection.commit()
    return {"stored_families": stored, "completeness": enrichment["completeness"]}


def due_fotmob_details(connection: Connection[Any], *, limit: int = 50) -> list[tuple[Any, ...]]:
    """Priority-ordered FotMob-mapped fixtures awaiting enrichment or refresh."""
    return connection.execute(
        """SELECT f.fixture_id, m.provider_match_id, f.kickoff_at, f.status,
                  coalesce(obs.provider_home_team_id, ''), coalesce(obs.provider_away_team_id, '')
           FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id = m.provider_id AND p.code = 'fotmob'
           JOIN football.product_effective_fixtures f ON f.fixture_id = m.match_id
           LEFT JOIN LATERAL (
               SELECT provider_home_team_id, provider_away_team_id
               FROM football.product_provider_fixture_observations o
               WHERE o.provider_code = 'fotmob' AND o.provider_match_id = m.provider_match_id
               ORDER BY observed_at DESC LIMIT 1
           ) obs ON true
           LEFT JOIN football.product_provider_refresh_state st
             ON st.provider_code = 'fotmob'
            AND st.resource_name = 'rich-match:' || m.provider_match_id
           WHERE m.valid_to IS NULL AND m.mapping_confidence = 1
             AND (st.next_attempt_at IS NULL OR st.next_attempt_at <= clock_timestamp())
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_provider_resource_observations r
                 WHERE r.provider_code = 'fotmob' AND r.canonical_fixture_id = f.fixture_id
                   AND r.resource_type = 'STATISTICS'
                   AND (
                       f.status <> 'FINISHED'
                       OR r.point_in_time_eligibility = 'INELIGIBLE_POST_MATCH'
                   )
             )
           ORDER BY
             (f.status IN ('LIVE', 'HALF_TIME')) DESC,
             (f.status = 'FINISHED' AND f.kickoff_at >= now() - interval '7 days') DESC,
             (
                 f.kickoff_at >= now() - interval '1 day'
                 AND f.kickoff_at <= now() + interval '2 days'
             ) DESC,
             f.kickoff_at DESC
           LIMIT %s""",
        (limit,),
    ).fetchall()


def recover_fotmob_details(
    sync: OperationalProviderSync, client: FotmobClient, *, limit: int = 50
) -> dict[str, int]:
    """Run bounded priority-ordered FotMob match enrichment recovery."""
    if not getattr(client, "_access_approved", True):
        return {"checked": 0, "enriched": 0, "failed": 0, "resources_stored": 0, "skipped": 1}
    targets = due_fotmob_details(sync.connection, limit=limit)
    counts = {"checked": 0, "enriched": 0, "failed": 0, "resources_stored": 0}
    for fixture_id, native_id, kickoff_at, status, home_pid, away_pid in targets:
        counts["checked"] += 1
        try:
            res = enrich_fotmob_fixture(
                sync,
                client,
                fixture_id,
                str(native_id),
                kickoff_at,
                match_status=str(status),
                home_provider_team_id=str(home_pid),
                away_provider_team_id=str(away_pid),
                is_post_match=(status == "FINISHED"),
            )
            counts["enriched"] += 1
            counts["resources_stored"] += int(res["stored_families"])
        except (ProviderFetchError, FotmobAccessError, FotmobPayloadError, ValueError) as error:
            counts["failed"] += 1
            _record_refresh_state(
                sync.connection, str(native_id), success=False, error=str(error)[:200]
            )
            sync.connection.commit()
    return counts


_BACKLOG_BUCKETS = (
    "d.reason = 'provider season label unavailable'",
    "d.reason = 'no exact canonical candidate'",
    (
        "d.disposition = 'CONTRADICTORY' AND d.reason NOT IN "
        "('provider season label unavailable', 'no exact canonical candidate')"
    ),
    (
        "d.disposition = 'REVIEW_REQUIRED' AND d.reason NOT IN "
        "('provider season label unavailable', 'no exact canonical candidate')"
    ),
)


def remediate_fotmob_backlog(
    sync: OperationalProviderSync,
    *,
    limit: int = 100,
) -> dict[str, Any]:
    """Replay prioritized FotMob REVIEW_REQUIRED/CONTRADICTORY observations."""
    lock = sync.connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", ("fotmob-backlog-remediate",)
    ).fetchone()
    sync.connection.commit()
    if lock is None or not lock[0]:
        return {
            "skipped_reason": "CONCURRENT_PASS",
            "checked": 0,
            "resolved": 0,
            "still_held": 0,
            "errors": 0,
        }
    try:
        rows: list[tuple[Any, ...]] = []
        for bucket_pred in _BACKLOG_BUCKETS:
            remaining = limit - len(rows)
            if remaining <= 0:
                break
            batch = sync.connection.execute(
                f"""WITH eligible AS (
                       SELECT d.provider_match_id, d.disposition, d.reason
                       FROM football.native_latest_mapping_decisions d
                       LEFT JOIN football.product_provider_history_discovery disp
                         ON disp.provider_code = 'fotmob'
                        AND disp.resource_name = 'backlog-replay:' || d.provider_match_id
                       WHERE d.provider_code = 'fotmob'
                         AND d.disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
                         AND ({bucket_pred})
                         AND (disp.next_attempt_at IS NULL
                              OR disp.next_attempt_at <= clock_timestamp())
                   )
                   SELECT o.provider_match_id, o.provider_competition_id,
                          o.provider_home_team_id, o.provider_away_team_id,
                          o.provider_home_team_name, o.provider_away_team_name,
                          o.kickoff_at, o.canonical_status, o.provider_status,
                          o.home_score, o.away_score, o.match_minute, o.added_time,
                          o.period, o.source_updated_at, o.observed_at,
                          o.provider_competition_name, o.source_snapshot_id,
                          o.result_score_basis,
                          e.disposition, e.reason
                   FROM eligible e
                   JOIN LATERAL (
                       SELECT o.provider_match_id, o.provider_competition_id,
                              o.provider_home_team_id, o.provider_away_team_id,
                              o.provider_home_team_name, o.provider_away_team_name,
                              o.kickoff_at, o.canonical_status, o.provider_status,
                              o.home_score, o.away_score, o.match_minute, o.added_time,
                              o.period, o.source_updated_at, o.observed_at,
                              o.provider_competition_name, o.source_snapshot_id,
                              o.result_score_basis
                       FROM football.product_provider_fixture_observations o
                       WHERE o.provider_code = 'fotmob'
                         AND o.provider_match_id = e.provider_match_id
                       ORDER BY o.observed_at DESC, o.observation_id DESC
                       LIMIT 1
                   ) o ON true
                   ORDER BY o.kickoff_at DESC, o.provider_match_id ASC
                   LIMIT %s""",
                (remaining,),
            ).fetchall()
            rows.extend(batch)
        counts = {"checked": 0, "resolved": 0, "still_held": 0, "errors": 0}
        for row in rows:
            counts["checked"] += 1
            source = row[:19]
            native_id = str(source[0])
            try:
                with sync.connection.transaction():
                    fixture_id = sync.reconcile_retained_observation(source, create_missing=True)
                if fixture_id is not None:
                    counts["resolved"] += 1
                    with sync.connection.transaction():
                        _clear_backlog_cooldown(sync.connection, native_id)
                else:
                    counts["still_held"] += 1
                    with sync.connection.transaction():
                        _record_backlog_cooldown(sync.connection, native_id, str(row[20]))
            except (psycopg.Error, OSError, ValueError, RuntimeError) as error:
                counts["errors"] += 1
                with sync.connection.transaction():
                    _record_backlog_cooldown(sync.connection, native_id, str(error)[:200])
            sync.connection.commit()
        return counts
    finally:
        sync.connection.execute(
            "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", ("fotmob-backlog-remediate",)
        )
        sync.connection.commit()


def _clear_backlog_cooldown(connection: Connection[Any], native_id: str) -> None:
    connection.execute(
        """UPDATE football.product_provider_history_discovery
           SET last_attempt_at = clock_timestamp(),
               next_attempt_at = clock_timestamp(),
               last_error = NULL
           WHERE provider_code = 'fotmob' AND resource_name = %s""",
        (f"backlog-replay:{native_id}",),
    )


def _record_backlog_cooldown(connection: Connection[Any], native_id: str, reason: str) -> None:
    connection.execute(
        """INSERT INTO football.product_provider_history_discovery
           (provider_code, resource_name, last_attempt_at, next_attempt_at, last_error)
           VALUES ('fotmob', %s, clock_timestamp(),
                   clock_timestamp() + interval '1 day', %s)
           ON CONFLICT (provider_code, resource_name) DO UPDATE
           SET last_attempt_at = clock_timestamp(),
               next_attempt_at = clock_timestamp() + interval '1 day',
               last_error = EXCLUDED.last_error""",
        (f"backlog-replay:{native_id}", reason[:200]),
    )


def extract_fotmob_coaches(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract home/away coaches from FotMob lineup without fabricating missing fields."""
    content = _as_map(data.get("content"))
    lineup = _as_map(content.get("lineup"))
    coaches: list[dict[str, Any]] = []
    for side, key_pair in (("home", ("homeTeam", "home")), ("away", ("awayTeam", "away"))):
        team_obj = _as_map(lineup.get(key_pair[0])) or _as_map(lineup.get(key_pair[1]))
        coach = _as_map(team_obj.get("coach"))
        raw_id = coach.get("id")
        raw_name = coach.get("name")
        if raw_id is None or isinstance(raw_id, bool) or not str(raw_id).strip():
            continue
        native_id = str(raw_id).strip()
        name = str(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else None
        formation = team_obj.get("formation")
        coaches.append(
            {
                "side": side,
                "native_coach_id": native_id,
                "canonical_coach_id": stable_id("coach", "fotmob", native_id),
                "name": name,
                "normalized_name": " ".join(fold(name).split()) if name else None,
                "formation": str(formation).strip() if isinstance(formation, str) else None,
            }
        )
    return coaches


def persist_fotmob_coach_observations(
    sync: OperationalProviderSync,
    fixture_id: UUID,
    kickoff_at: datetime,
    data: Mapping[str, Any],
    response: FotmobResponse,
    snapshot_id: UUID,
) -> int:
    """Persist point-in-time FotMob coach observations using #1019's shared contract."""
    coaches = extract_fotmob_coaches(data)
    if not coaches:
        return 0
    fixture_row = sync.connection.execute(
        "SELECT home_team_id, away_team_id FROM football.product_effective_fixtures "
        "WHERE fixture_id = %s",
        (fixture_id,),
    ).fetchone()
    if fixture_row is None:
        return 0
    team_by_side = {"home": fixture_row[0], "away": fixture_row[1]}
    inserted = 0
    for entry in coaches:
        team_id = team_by_side.get(entry["side"])
        if team_id is None:
            continue
        coach_id = entry["canonical_coach_id"]
        obs_id = stable_id("coach-observation", team_id, coach_id, kickoff_at, response.sha256)
        cur = sync.connection.execute(
            """INSERT INTO football.product_coach_observations (
                   coach_observation_id, team_id, coach_id, provider_coach_id,
                   effective_at, observed_at, known_at, provider,
                   source_snapshot_id, source_checksum
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'fotmob', %s, %s)
               ON CONFLICT (team_id, coach_id, effective_at, source_checksum) DO NOTHING""",
            (
                obs_id,
                team_id,
                coach_id,
                entry["native_coach_id"],
                kickoff_at,
                response.fetched_at,
                response.fetched_at,
                snapshot_id,
                response.sha256,
            ),
        )
        inserted += cur.rowcount
    return inserted


def backfill_fotmob_coach_observations(
    connection: Connection[Any], *, limit: int = 500
) -> dict[str, int]:
    """Backfill FotMob coach observations from retained LINEUPS resource payloads."""
    rows = connection.execute(
        """SELECT f.home_team_id, f.away_team_id, f.kickoff_at, r.payload,
                  r.observed_at, r.known_at, r.source_snapshot_id, r.source_checksum
           FROM football.product_uncontested_provider_resources r
           JOIN football.product_effective_fixtures f ON f.fixture_id = r.canonical_fixture_id
           WHERE r.provider_code = 'fotmob' AND r.resource_type = 'LINEUPS'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_coach_observations c
                 WHERE c.source_checksum = r.source_checksum AND c.provider = 'fotmob'
             )
           ORDER BY f.kickoff_at DESC
           LIMIT %s""",
        (limit,),
    ).fetchall()
    counts = {"checked": 0, "inserted": 0}
    for home_id, away_id, kickoff_at, payload, observed_at, known_at, snap_id, checksum in rows:
        counts["checked"] += 1
        coaches = extract_fotmob_coaches({"content": {"lineup": _as_map(payload)}})
        team_by_side = {"home": home_id, "away": away_id}
        for entry in coaches:
            team_id = team_by_side.get(entry["side"])
            if team_id is None:
                continue
            coach_id = entry["canonical_coach_id"]
            obs_id = stable_id("coach-observation", team_id, coach_id, kickoff_at, checksum)
            cur = connection.execute(
                """INSERT INTO football.product_coach_observations (
                       coach_observation_id, team_id, coach_id, provider_coach_id,
                       effective_at, observed_at, known_at, provider,
                       source_snapshot_id, source_checksum
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'fotmob', %s, %s)
                   ON CONFLICT (team_id, coach_id, effective_at, source_checksum) DO NOTHING""",
                (
                    obs_id,
                    team_id,
                    coach_id,
                    entry["native_coach_id"],
                    kickoff_at,
                    observed_at,
                    known_at or observed_at,
                    snap_id,
                    checksum,
                ),
            )
            counts["inserted"] += cur.rowcount
    connection.commit()
    return counts


def audit_fotmob_coach_integrity(connection: Connection[Any]) -> dict[str, int]:
    """Audit FotMob coach observations, conflicting team kickoffs, and unbackfilled lineups."""
    obs = connection.execute(
        """SELECT count(*), count(DISTINCT coach_id), count(DISTINCT team_id)
           FROM football.product_coach_observations WHERE provider = 'fotmob'"""
    ).fetchone()
    conflicts = connection.execute(
        """SELECT count(*) FROM (
               SELECT team_id, effective_at FROM football.product_coach_observations
               WHERE provider = 'fotmob' GROUP BY 1, 2 HAVING count(DISTINCT coach_id) > 1
           ) c"""
    ).fetchone()
    backlog = connection.execute(
        """SELECT count(*) FROM football.product_uncontested_provider_resources r
           WHERE r.provider_code = 'fotmob' AND r.resource_type = 'LINEUPS'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_coach_observations c
                 WHERE c.source_checksum = r.source_checksum AND c.provider = 'fotmob'
             )"""
    ).fetchone()
    return {
        "total_observations": int(obs[0]) if obs else 0,
        "distinct_coaches": int(obs[1]) if obs else 0,
        "teams_with_coach": int(obs[2]) if obs else 0,
        "conflicting_team_kickoffs": int(conflicts[0]) if conflicts else 0,
        "unbackfilled_fotmob_lineups": int(backlog[0]) if backlog else 0,
    }
