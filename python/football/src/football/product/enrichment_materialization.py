"""Materialize retained provider LINEUPS resources into canonical lineup and player tables."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.domain import stable_id

_POSITION_BY_ID = {
    0: "SUB",
    1: "GK",
    2: "DEF",
    3: "MID",
    4: "FWD",
}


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
    """Return list of (native_player_id, role, position, normalized_position, slot_order)."""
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
) -> dict[str, UUID]:
    """Resolve existing player mappings or create deterministic canonical players & mappings."""
    if not native_ids:
        return {}
    existing = {
        str(row[0]): row[1]
        for row in connection.execute(
            """SELECT provider_player_id, player_id
               FROM football.player_provider_mappings
               WHERE provider_id = %s AND provider_player_id = ANY(%s)
                 AND valid_to IS NULL""",
            (provider_id, list(native_ids)),
        ).fetchall()
    }
    created_players = 0
    created_mappings = 0
    for pid in native_ids:
        if pid in existing:
            continue
        canonical_id = stable_id("player", provider_code, pid)
        cur_p = connection.execute(
            "INSERT INTO football.players (id) VALUES (%s) ON CONFLICT (id) DO NOTHING",
            (canonical_id,),
        )
        created_players += cur_p.rowcount
        mapping_id = stable_id("player-mapping", provider_code, pid)
        cur_m = connection.execute(
            """INSERT INTO football.player_provider_mappings (
                   id, player_id, provider_id, provider_player_id,
                   valid_from, first_seen_at, last_seen_at,
                   mapping_method, mapping_confidence, source_snapshot_id
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'deterministic', 1, %s)
               ON CONFLICT DO NOTHING""",
            (
                mapping_id,
                canonical_id,
                provider_id,
                pid,
                observed_at,
                observed_at,
                observed_at,
                snapshot_id,
            ),
        )
        created_mappings += cur_m.rowcount
        existing[pid] = canonical_id
    return existing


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
    stats = {"lineups": 0, "players": 0}
    side_specs = (
        (home_team_id, _as_map(payload.get("homeTeam")) or _as_map(payload.get("home"))),
        (away_team_id, _as_map(payload.get("awayTeam")) or _as_map(payload.get("away"))),
    )
    all_pids: list[str] = []
    parsed_sides: list[tuple[UUID, Mapping[str, Any], list[tuple[str, str, str, str, int]]]] = []
    for team_id, team_obj in side_specs:
        if not team_obj:
            continue
        players = _extract_side_players(team_obj)
        if not players:
            continue
        all_pids.extend(p[0] for p in players)
        parsed_sides.append((team_id, team_obj, players))
    if not parsed_sides:
        return stats
    player_map = _ensure_player_mappings(
        connection,
        provider_id,
        provider_code,
        sorted(set(all_pids)),
        snapshot_id,
        observed_at,
    )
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
        lineup_id = stable_id("lineup-observation", fixture_id, team_id, "CONFIRMED", checksum)
        cur = connection.execute(
            """INSERT INTO football.product_lineup_observations (
                   lineup_observation_id, fixture_id, team_id, kickoff_at,
                   lineup_mode, formation, coach_id, provider_coach_id,
                   coach_context, observed_at, known_at, provider,
                   source_snapshot_id, source_checksum
               ) VALUES (%s, %s, %s, %s, 'CONFIRMED', %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (fixture_id, team_id, lineup_mode, source_checksum) DO NOTHING""",
            (
                lineup_id,
                fixture_id,
                team_id,
                kickoff_at,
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
        for pid, role, pos, norm_pos, slot in players:
            canonical_pid = player_map.get(pid)
            pcur = connection.execute(
                """INSERT INTO football.product_lineup_players (
                       lineup_observation_id, canonical_player_id, provider_player_id,
                       role, position, normalized_position, slot_order,
                       availability_state, slot_status
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'AVAILABLE_CONFIRMED', %s)
                   ON CONFLICT DO NOTHING""",
                (
                    lineup_id,
                    canonical_pid,
                    pid,
                    role,
                    pos,
                    norm_pos,
                    slot,
                    "RESOLVED" if canonical_pid is not None else "UNRESOLVED",
                ),
            )
            stats["players"] += pcur.rowcount
    return stats


def materialize_retained_lineups(
    connection: Connection[Any],
    *,
    provider_code: str = "fotmob",
    limit: int = 500,
) -> dict[str, int]:
    """Drain retained LINEUPS resource observations into canonical lineup and player tables."""
    provider_id = _provider_id(connection, provider_code)
    if provider_id is None:
        return {"checked": 0, "lineups": 0, "players": 0}
    rows = connection.execute(
        """SELECT f.fixture_id, f.home_team_id, f.away_team_id, f.kickoff_at,
                  r.payload, r.observed_at, r.known_at, r.source_snapshot_id, r.source_checksum
           FROM football.product_uncontested_provider_resources r
           JOIN football.product_effective_fixtures f ON f.fixture_id = r.canonical_fixture_id
           WHERE r.provider_code = %s AND r.resource_type = 'LINEUPS'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_lineup_observations lo
                 WHERE lo.fixture_id = f.fixture_id
                   AND lo.provider = %s
                   AND lo.source_checksum = r.source_checksum
             )
           ORDER BY f.kickoff_at DESC
           LIMIT %s""",
        (provider_code, provider_code, limit),
    ).fetchall()
    totals = {"checked": 0, "lineups": 0, "players": 0}
    for (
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
        totals["checked"] += 1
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
            totals["lineups"] += res["lineups"]
            totals["players"] += res["players"]
    connection.commit()
    return totals
