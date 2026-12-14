"""Materialize retained & live LINEUPS resources into canonical lineup and player tables."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection

from football.product.domain import stable_id

_POSITION_BY_ID = {
    0: "SUB",
    1: "GK",
    2: "DEF",
    3: "MID",
    4: "FWD",
}
_MATERIALIZE_ERRORS = (psycopg.Error, OSError, ValueError, KeyError, TypeError)


def _as_map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _normalize_position(raw: Any) -> tuple[str, str]:
    if isinstance(raw, int) and raw in _POSITION_BY_ID:
        pos = _POSITION_BY_ID[raw]
        return pos, pos
    text = str(raw).strip() if raw is not None else ""
    if not text or text == "None":
        return "UNKNOWN", "UNKNOWN"
    upper = text.upper()
    if upper in {"G", "GK", "GOALKEEPER"}:
        return text, "GK"
    if upper in {"D", "DEF", "DEFENDER", "CB", "LB", "RB", "WB", "LWB", "RWB"}:
        return text, "DEF"
    if upper in {"M", "MID", "MIDFIELDER", "CM", "CDM", "CAM", "LM", "RM"}:
        return text, "MID"
    if upper in {"F", "FWD", "FORWARD", "ST", "CF", "LW", "RW", "STRIKER", "ATTACKER"}:
        return text, "FWD"
    return text, upper


def _extract_side_players(team_obj: Mapping[str, Any]) -> list[tuple[str, str, str, str, int]]:
    """Extract (native_player_id, role, position, normalized_position, slot_order) from FotMob."""
    players: list[tuple[str, str, str, str, int]] = []
    seen_ids: set[str] = set()
    slot = 0
    for role, keys in (("STARTER", ("starters", "starting")), ("BENCH", ("subs", "substitutes"))):
        entries: list[Any] = []
        for k in keys:
            found = _as_list(team_obj.get(k))
            if found:
                entries = found
                break
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            raw_pid = entry.get("id") or entry.get("playerId")
            if raw_pid is None or isinstance(raw_pid, bool):
                continue
            pid = str(raw_pid).strip()
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            pos_raw = (
                entry.get("positionStringShort")
                or entry.get("position")
                or entry.get("usualPlayingPositionId")
                or entry.get("positionId")
            )
            pos, norm_pos = _normalize_position(pos_raw)
            players.append((pid, role, pos, norm_pos, slot))
            slot += 1
    return players


def _soccerway_slot_index(source_key: Any, fallback: int) -> int:
    text = str(source_key or "")
    tail = text.rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else fallback


def _extract_soccerway_sides(
    payload: Mapping[str, Any], home_team_id: UUID, away_team_id: UUID
) -> list[tuple[UUID, Mapping[str, Any], list[tuple[str, str, str, str, int]]]]:
    """Extract side players from Soccerway's PlayerObservationV2 `observations` payload."""
    observations = _as_list(payload.get("observations"))
    if not observations:
        return []
    by_team: dict[UUID, list[tuple[str, str, str, str, int]]] = {}
    seen_by_team: dict[UUID, set[str]] = {}
    for idx, obs in enumerate(observations):
        if not isinstance(obs, Mapping):
            continue
        team_map = _as_map(obs.get("team"))
        player_map = _as_map(obs.get("player"))
        raw_tid = team_map.get("canonical_id")
        raw_pid = player_map.get("provider_native_id") or player_map.get("id")
        if not raw_tid or not raw_pid:
            continue
        try:
            team_id = UUID(str(raw_tid))
        except ValueError:
            continue
        if team_id not in {home_team_id, away_team_id}:
            continue
        pid = str(raw_pid).strip()
        if not pid or pid in seen_by_team.setdefault(team_id, set()):
            continue
        seen_by_team[team_id].add(pid)
        slot_idx = _soccerway_slot_index(obs.get("source_record_key"), idx)
        role_raw = str(obs.get("role") or "").upper()
        role = (
            role_raw
            if role_raw in {"STARTER", "BENCH"}
            else ("STARTER" if slot_idx < 11 else "BENCH")
        )
        pos, norm_pos = _normalize_position(obs.get("position"))
        by_team.setdefault(team_id, []).append(
            (pid, role, pos, norm_pos, len(by_team.get(team_id, [])))
        )
    return [(tid, {}, plist) for tid, plist in by_team.items() if plist]


def _provider_id(connection: Connection[Any], provider_code: str) -> UUID | None:
    row = connection.execute(
        "SELECT id FROM football.providers WHERE code = %s",
        (provider_code,),
    ).fetchone()
    return row[0] if row else None


def _ensure_player_mappings(
    connection: Connection[Any],
    provider_id: UUID,
    provider_code: str,
    native_ids: Sequence[str],
    snapshot_id: UUID,
    observed_at: datetime,
) -> tuple[dict[str, UUID | None], int]:
    """Resolve existing player mappings or create provider-scoped deterministic identities.

    Ambiguous active mappings (>1 distinct canonical player_id) are left unresolved (None)
    and never guessed or merged by name similarity.
    """
    if not native_ids:
        return {}, 0
    rows = connection.execute(
        """SELECT provider_player_id, player_id
           FROM football.player_provider_mappings
           WHERE provider_id = %s AND provider_player_id = ANY(%s)
             AND valid_to IS NULL""",
        (provider_id, list(native_ids)),
    ).fetchall()
    candidates: dict[str, set[UUID]] = {}
    for raw_pid, player_id in rows:
        candidates.setdefault(str(raw_pid), set()).add(player_id)
    resolved: dict[str, UUID | None] = {}
    unresolved = 0
    for pid in native_ids:
        found = candidates.get(pid, set())
        if len(found) > 1:
            resolved[pid] = None
            unresolved += 1
            continue
        if len(found) == 1:
            resolved[pid] = next(iter(found))
            continue
        canonical_id = stable_id("player", provider_code, pid)
        resolved[pid] = canonical_id
    missing_pids = [pid for pid in native_ids if pid not in candidates]
    if missing_pids:
        player_ids = [resolved[pid] for pid in missing_pids if resolved[pid] is not None]
        mapping_ids = [stable_id("player-mapping", provider_code, pid) for pid in missing_pids]
        connection.execute(
            "INSERT INTO football.players (id) SELECT unnest(%s::uuid[])"
            " ON CONFLICT (id) DO NOTHING",
            (player_ids,),
        )
        connection.execute(
            """INSERT INTO football.player_provider_mappings (
                   id, player_id, provider_id, provider_player_id,
                   valid_from, first_seen_at, last_seen_at,
                   mapping_method, mapping_confidence, source_snapshot_id
               )
               SELECT u.mapping_id, u.player_id, %s, u.native_id,
                      %s, %s, %s, 'deterministic', 1, %s
               FROM unnest(%s::uuid[], %s::uuid[], %s::text[])
                    AS u(mapping_id, player_id, native_id)
               ON CONFLICT DO NOTHING""",
            (
                provider_id,
                observed_at,
                observed_at,
                observed_at,
                snapshot_id,
                mapping_ids,
                player_ids,
                missing_pids,
            ),
        )
    return resolved, unresolved


def _parsed_sides(
    payload: Mapping[str, Any], home_team_id: UUID, away_team_id: UUID
) -> list[tuple[UUID, Mapping[str, Any], list[tuple[str, str, str, str, int]]]]:
    side_specs = (
        (home_team_id, _as_map(payload.get("homeTeam")) or _as_map(payload.get("home"))),
        (away_team_id, _as_map(payload.get("awayTeam")) or _as_map(payload.get("away"))),
    )
    parsed: list[tuple[UUID, Mapping[str, Any], list[tuple[str, str, str, str, int]]]] = []
    for team_id, team_obj in side_specs:
        if not team_obj:
            continue
        players = _extract_side_players(team_obj)
        if players:
            parsed.append((team_id, team_obj, players))
    if parsed:
        return parsed
    return _extract_soccerway_sides(payload, home_team_id, away_team_id)


def materialize_lineup_payload(
    connection: Connection[Any],
    *,
    provider_code: str,
    provider_id: UUID,
    fixture_id: UUID,
    home_team_id: UUID,
    away_team_id: UUID,
    kickoff_at: datetime,
    payload: Mapping[str, Any],
    observed_at: datetime,
    known_at: datetime,
    snapshot_id: UUID,
    checksum: str,
) -> dict[str, int]:
    """Persist canonical lineup observations, players, and mappings for one LINEUPS payload."""
    effective_known = max(known_at, observed_at)
    stats = {"lineups": 0, "players": 0, "unresolved": 0, "contradictory": 0}
    parsed_sides = _parsed_sides(payload, home_team_id, away_team_id)
    if not parsed_sides:
        return stats
    # Cross-team contradiction: same native player ID listed on both sides in one fixture.
    side_pids = [{p[0] for p in plist} for _, _, plist in parsed_sides]
    conflicting_pids = set.intersection(*side_pids) if len(side_pids) > 1 else set()
    all_pids = sorted({pid for plist in side_pids for pid in plist} - conflicting_pids)
    player_map, unresolved_count = _ensure_player_mappings(
        connection, provider_id, provider_code, all_pids, snapshot_id, observed_at
    )
    stats["unresolved"] += unresolved_count
    for team_id, team_obj, players in parsed_sides:
        coach = _as_map(team_obj.get("coach"))
        raw_cid = coach.get("id")
        native_cid = (
            str(raw_cid).strip()
            if raw_cid is not None and not isinstance(raw_cid, bool) and str(raw_cid).strip()
            else None
        )
        coach_id = stable_id("coach", provider_code, native_cid) if native_cid else None
        formation_raw = team_obj.get("formation")
        formation = (
            str(formation_raw).strip()
            if isinstance(formation_raw, str) and formation_raw.strip()
            else None
        )
        has_starters = any(role == "STARTER" for _, role, _, _, _ in players)
        lineup_mode = "CONFIRMED" if has_starters else "UNKNOWN"
        lineup_id = stable_id("lineup-observation", fixture_id, team_id, lineup_mode, checksum)
        cur = connection.execute(
            """INSERT INTO football.product_lineup_observations (
                   lineup_observation_id, fixture_id, team_id, kickoff_at,
                   lineup_mode, formation, coach_id, provider_coach_id,
                   coach_context, observed_at, known_at, provider,
                   source_snapshot_id, source_checksum
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (fixture_id, team_id, lineup_mode, source_checksum) DO NOTHING""",
            (
                lineup_id,
                fixture_id,
                team_id,
                kickoff_at,
                lineup_mode,
                formation,
                coach_id,
                native_cid,
                "KNOWN" if coach_id is not None else "UNKNOWN",
                observed_at,
                effective_known,
                provider_code,
                snapshot_id,
                checksum,
            ),
        )
        if cur.rowcount == 0:
            continue
        stats["lineups"] += 1
        c_pids: list[UUID | None] = []
        n_pids: list[str] = []
        roles: list[str] = []
        positions: list[str] = []
        norm_positions: list[str] = []
        slots: list[int] = []
        statuses: list[str] = []
        for pid, role, pos, norm_pos, slot in players:
            if pid in conflicting_pids:
                canonical_pid = None
                stats["contradictory"] += 1
            else:
                canonical_pid = player_map.get(pid)
            c_pids.append(canonical_pid)
            n_pids.append(pid)
            roles.append(role)
            positions.append(pos)
            norm_positions.append(norm_pos)
            slots.append(slot)
            statuses.append("RESOLVED" if canonical_pid is not None else "UNRESOLVED")
        pcur = connection.execute(
            """INSERT INTO football.product_lineup_players (
                   lineup_observation_id, canonical_player_id, provider_player_id,
                   role, position, normalized_position, slot_order,
                   availability_state, slot_status
               )
               SELECT %s, u.canonical_pid, u.native_pid, u.role, u.pos,
                      u.norm_pos, u.slot, 'AVAILABLE_CONFIRMED', u.slot_status
               FROM unnest(
                   %s::uuid[], %s::text[], %s::text[], %s::text[],
                   %s::text[], %s::smallint[], %s::text[]
               ) AS u(canonical_pid, native_pid, role, pos, norm_pos, slot, slot_status)
               ON CONFLICT DO NOTHING""",
            (lineup_id, c_pids, n_pids, roles, positions, norm_positions, slots, statuses),
        )
        stats["players"] += pcur.rowcount if pcur.rowcount > 0 else len(players)
    return stats


def _record_materialization_state(
    connection: Connection[Any],
    provider_code: str,
    resource_id: UUID,
    *,
    error: str | None,
) -> None:
    """Persist rejected or failed LINEUPS resource state with exponential backoff."""
    resource_name = f"lineup-materialize:{resource_id}"
    err_text = error[:300] if error is not None else None
    connection.execute(
        """INSERT INTO football.product_provider_refresh_state AS s (
               provider_code, resource_name, last_attempt_at, last_success_at,
               next_attempt_at, failed_requests, last_error
           ) VALUES (
               %(provider)s, %(resource)s, clock_timestamp(),
               CASE WHEN %(error)s::text IS NULL THEN clock_timestamp() ELSE NULL END,
               CASE WHEN %(error)s::text IS NULL THEN clock_timestamp()
                    ELSE clock_timestamp() + interval '1 hour' END,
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
                       interval '7 days',
                       interval '1 hour' * power(2, least(s.failed_requests, 6))
                   )
               END,
               last_error = excluded.last_error""",
        {"provider": provider_code, "resource": resource_name, "error": err_text},
    )


def point_in_time_lineups(
    connection: Connection[Any],
    fixture_id: UUID,
    *,
    knowledge_cutoff: datetime,
    pre_match_only: bool = True,
) -> list[dict[str, Any]]:
    """Return lineup observations strictly available at ``knowledge_cutoff`` without leakage."""
    rows = connection.execute(
        """SELECT DISTINCT ON (lo.team_id)
                  lo.lineup_observation_id, lo.team_id, lo.lineup_mode,
                  lo.formation, lo.coach_id, lo.provider, lo.observed_at, lo.known_at
           FROM football.product_lineup_observations lo
           WHERE lo.fixture_id = %s
             AND lo.known_at <= %s
             AND (NOT %s OR lo.known_at <= lo.kickoff_at)
           ORDER BY lo.team_id,
                    (lo.lineup_mode = 'CONFIRMED') DESC,
                    lo.known_at DESC,
                    lo.observed_at DESC""",
        (fixture_id, knowledge_cutoff, pre_match_only),
    ).fetchall()
    return [
        {
            "lineup_observation_id": str(r[0]),
            "team_id": str(r[1]),
            "lineup_mode": r[2],
            "formation": r[3],
            "coach_id": str(r[4]) if r[4] else None,
            "provider": r[5],
            "observed_at": r[6].isoformat(),
            "known_at": r[7].isoformat(),
        }
        for r in rows
    ]


def audit_lineup_materialization(
    connection: Connection[Any], *, provider_code: str | None = None
) -> dict[str, Any]:
    """Return explicit counts of retained, materialized, pending, and failed LINEUPS resources."""
    providers = [provider_code] if provider_code else ["fotmob", "soccerway"]
    rows = connection.execute(
        """SELECT r.provider_code,
                  count(*) AS total_uncontested,
                  count(*) FILTER (WHERE r.canonical_fixture_id IS NOT NULL) AS linked_to_fixture,
                  count(*) FILTER (WHERE f.kickoff_at IS NOT NULL
                      AND r.known_at <= f.kickoff_at) AS pre_kickoff,
                  count(*) FILTER (WHERE f.kickoff_at IS NOT NULL
                      AND r.known_at > f.kickoff_at) AS post_kickoff,
                  count(*) FILTER (WHERE f.fixture_id IS NOT NULL AND EXISTS (
                      SELECT 1 FROM football.product_lineup_observations lo
                      WHERE lo.fixture_id = f.fixture_id
                        AND lo.provider = r.provider_code
                        AND lo.source_checksum = r.source_checksum
                  )) AS materialized,
                  count(*) FILTER (WHERE f.fixture_id IS NOT NULL AND NOT EXISTS (
                      SELECT 1 FROM football.product_lineup_observations lo
                      WHERE lo.fixture_id = f.fixture_id
                        AND lo.provider = r.provider_code
                        AND lo.source_checksum = r.source_checksum
                  ) AND (st.next_attempt_at IS NULL
                         OR st.next_attempt_at <= clock_timestamp())) AS pending_eligible,
                  count(*) FILTER (WHERE st.failed_requests > 0
                      AND st.next_attempt_at > clock_timestamp()) AS in_backoff_failed
           FROM football.product_uncontested_provider_resources r
           LEFT JOIN football.product_effective_fixtures f
             ON f.fixture_id = r.canonical_fixture_id
           LEFT JOIN football.product_provider_refresh_state st
             ON st.provider_code = r.provider_code
            AND st.resource_name = 'lineup-materialize:' || r.resource_observation_id
           WHERE r.resource_type = 'LINEUPS' AND r.provider_code = ANY(%s)
           GROUP BY 1 ORDER BY 1""",
        (providers,),
    ).fetchall()
    return {
        str(r[0]): {
            "total_uncontested": int(r[1]),
            "linked_to_fixture": int(r[2]),
            "pre_kickoff": int(r[3]),
            "post_kickoff": int(r[4]),
            "materialized": int(r[5]),
            "pending_eligible": int(r[6]),
            "in_backoff_failed": int(r[7]),
        }
        for r in rows
    }


def materialize_retained_lineups(
    connection: Connection[Any],
    *,
    provider_code: str = "fotmob",
    limit: int = 500,
) -> dict[str, Any]:
    """Drain eligible retained LINEUPS resources into canonical lineup and player tables."""
    lock_key = f"lineup-materialize:{provider_code}"
    lock = connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (lock_key,)
    ).fetchone()
    connection.commit()
    if lock is None or not lock[0]:
        return {"skipped_reason": "CONCURRENT_PASS", "processed": 0, "lineups": 0, "players": 0}
    try:
        provider_id = _provider_id(connection, provider_code)
        if provider_id is None:
            return {
                "skipped_reason": "UNKNOWN_PROVIDER",
                "processed": 0,
                "lineups": 0,
                "players": 0,
            }
        rows = connection.execute(
            """SELECT r.resource_observation_id, f.fixture_id, f.home_team_id, f.away_team_id,
                      f.kickoff_at, r.payload, r.observed_at, r.known_at,
                      r.source_snapshot_id, r.source_checksum
               FROM football.product_uncontested_provider_resources r
               JOIN football.product_effective_fixtures f
                 ON f.fixture_id = r.canonical_fixture_id
               LEFT JOIN football.product_provider_refresh_state st
                 ON st.provider_code = r.provider_code
                AND st.resource_name = 'lineup-materialize:' || r.resource_observation_id
               WHERE r.provider_code = %s AND r.resource_type = 'LINEUPS'
                 AND (st.next_attempt_at IS NULL OR st.next_attempt_at <= clock_timestamp())
                 AND NOT EXISTS (
                     SELECT 1 FROM football.product_lineup_observations lo
                     WHERE lo.fixture_id = f.fixture_id
                       AND lo.provider = %s
                       AND lo.source_checksum = r.source_checksum
                 )
               ORDER BY f.kickoff_at DESC, r.resource_observation_id ASC
               LIMIT %s""",
            (provider_code, provider_code, limit),
        ).fetchall()
        totals: dict[str, int] = {
            "eligible": len(rows),
            "processed": 0,
            "lineups": 0,
            "players": 0,
            "rejected": 0,
            "unresolved": 0,
            "contradictory": 0,
            "failed": 0,
        }
        for (
            resource_id,
            fixture_id,
            home_id,
            away_id,
            kickoff_at,
            payload,
            observed_at,
            known_at,
            snap_id,
            checksum,
        ) in rows:
            totals["processed"] += 1
            try:
                with connection.transaction():
                    res = materialize_lineup_payload(
                        connection,
                        provider_code=provider_code,
                        provider_id=provider_id,
                        fixture_id=fixture_id,
                        home_team_id=home_id,
                        away_team_id=away_id,
                        kickoff_at=kickoff_at,
                        payload=_as_map(payload),
                        observed_at=observed_at,
                        known_at=known_at or observed_at,
                        snapshot_id=snap_id,
                        checksum=checksum,
                    )
                    if res["lineups"] == 0:
                        totals["rejected"] += 1
                        _record_materialization_state(
                            connection,
                            provider_code,
                            resource_id,
                            error="EMPTY_OR_UNPARSEABLE_LINEUPS",
                        )
                    else:
                        _record_materialization_state(
                            connection, provider_code, resource_id, error=None
                        )
                    totals["lineups"] += res["lineups"]
                    totals["players"] += res["players"]
                    totals["unresolved"] += res["unresolved"]
                    totals["contradictory"] += res["contradictory"]
            except _MATERIALIZE_ERRORS as error:
                totals["failed"] += 1
                with connection.transaction():
                    _record_materialization_state(
                        connection, provider_code, resource_id, error=str(error)
                    )
            connection.commit()
        return totals
    finally:
        connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (lock_key,))
        connection.commit()
