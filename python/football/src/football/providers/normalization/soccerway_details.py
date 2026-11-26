"""Normalize Soccerway's public match queries against the matching page and lineup."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any, Literal

from football.contracts.observations_v2 import LineupMemberV2
from football.contracts.observations_v3 import PlayerStatisticObservationV3
from football.providers.normalization.common import (
    ObservationCollector,
    array,
    count,
    object_value,
    required_text,
    text,
)
from football.providers.normalization.measurements import add_measurement, measurement
from football.providers.normalization.participants import emit_lineup, emit_player

type Role = Literal["STARTER", "BENCH"]
_ROLES: dict[tuple[int, str], Role] = {
    (11, "Starting Lineups"): "STARTER",
    (501, "Substitutes"): "BENCH",
}
_PLAYER_METRICS = {
    "matchminutesplayed": "minutes_played",
    "shotstotal": "shots",
    "shotsontarget": "shots_on_target",
    "goals": "goals",
    "assistsgoal": "assists",
    "cardsyellow": "yellow_cards",
    "cardsred": "red_cards",
    "passestotal": "passes",
    "passesaccurate": "accurate_passes",
    "tacklestotal": "tackles",
    "interceptions": "interceptions",
    "foulscommitted": "fouls",
    "savestotal": "saves",
    "expectedgoals": "expected_goals",
    "expectedassists": "expected_assists",
}


def _match_data(payload: object, field: str) -> Mapping[str, Any]:
    root = object_value(payload)
    if root.get("errors"):
        raise ValueError("Soccerway detail query returned errors")
    data = object_value(root.get("data"))
    if field not in data:
        raise ValueError("Soccerway detail query is missing its response field")
    return {} if data[field] is None else object_value(data[field])


def lineups(output: ObservationCollector, payload: object) -> None:
    event = _match_data(payload, "findEventById")
    if not event:
        return
    if count(object_value(event.get("eventStage")).get("eventStage")) not in (3, 10, 11):
        raise ValueError("Soccerway lineup response is not for a played final")
    participants = [object_value(row) for row in array(event.get("eventParticipants"))]
    sides = {object_value(row.get("type")).get("side"): row for row in participants}
    if len(participants) != 2 or set(sides) != {"HOME", "AWAY"}:
        raise ValueError("Soccerway lineup response needs one explicit team per side")
    if (sides["HOME"].get("id"), sides["AWAY"].get("id")) != output.context.source_participant_ids:
        raise ValueError("Soccerway lineup sides conflict with the match page")
    if output.context.source_team_ids is None:
        raise ValueError("Soccerway lineups require the match page team IDs")
    for side in ("HOME", "AWAY"):
        path = "json:/data/findEventById/eventParticipants/" + str(participants.index(sides[side]))
        with output.record(path):
            line = sides[side].get("lineup")
            if line is not None:
                _lineup(output, side.lower(), object_value(line), path + "/lineup")


def _lineup(output: ObservationCollector, side: str, line: Mapping[str, Any], path: str) -> None:
    team = output.context.source_team(side, path)
    roles = _lineup_roles(output, line.get("groups"), path)
    members: list[LineupMemberV2] = []
    seen: set[str] = set()
    for index, value in enumerate(array(line.get("players"))):
        player_path = f"{path}/players/{index}"
        with output.record(player_path):
            player = object_value(value)
            native_id = _player_id(player)
            if native_id in seen:
                raise ValueError("Soccerway lineup repeats a player")
            seen.add(native_id)
            role = roles.get(native_id)
            if role is not None:
                ref = emit_player(
                    output, {"name": player.get("listName")}, player_path, team, native_id=native_id
                )
                members.append(LineupMemberV2(player=ref, role=role))
    formation = _formation(output, line.get("formation"), path)
    if members or formation is not None:
        emit_lineup(
            output,
            path,
            team,
            members,
            coach=_coach(line.get("coaches")),
            formation=formation,
            confirmed=True,
        )


def _lineup_roles(output: ObservationCollector, groups: object, path: str) -> dict[str, Role]:
    roles: dict[str, Role] = {}
    for index, value in enumerate(array(groups)):
        group_path = f"{path}/groups/{index}"
        group = object_value(value)
        role = _ROLES.get((count(group.get("sortKey")) or 0, text(group.get("name")) or ""))
        if role is None:
            output.finding(
                "LINEUP_GROUP_UNKNOWN",
                group_path,
                "Unmapped Soccerway lineup group",
                severity="WARNING",
                evidence={"source_value": group.get("name")},
            )
            continue
        for player in array(group.get("playerIds")):
            native_id = required_text(player)
            if native_id in roles:
                raise ValueError("Soccerway lineup group membership repeats a player")
            roles[native_id] = role
    return roles


def _player_id(player: Mapping[str, Any]) -> str:
    native_id = required_text(player.get("participantId"))
    if player.get("id") != native_id or not re.fullmatch(r"[A-Za-z0-9]+", native_id):
        raise ValueError("Soccerway lineup player has conflicting native IDs")
    return native_id


def _coach(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    coaches = array(object_value(value).get("players"))
    if len(coaches) != 1:
        return None
    coach = object_value(coaches[0])
    return {"id": _player_id(coach), "name": required_text(coach.get("listName"))}


def _formation(output: ObservationCollector, raw: object, path: str) -> str | None:
    if raw is None:
        return None
    name = text(object_value(raw).get("name"))
    if name and re.fullmatch(r"[1-9](?:-[1-9]){2,4}", name):
        return name
    output.finding(
        "FORMATION_UNKNOWN",
        path + "/formation",
        "Unmapped Soccerway formation",
        severity="WARNING",
        evidence={"source_value": name},
    )
    return None


def player_statistics(output: ObservationCollector, payload: object) -> None:
    event = _match_data(payload, "findEventPMSById")
    if not event or event.get("stats") is None:
        return
    if (
        count(
            object_value(event.get("eventCurrentStage")).get("eventStageTypeForLivenessEvaluation")
        )
        != 3
    ):
        raise ValueError("Soccerway player statistics are not for a played final")
    _verify_player_event_scope(output, event)
    teams = output.context.source_player_teams
    if not teams:
        raise ValueError("Soccerway player statistics require independently scoped roster IDs")
    entries = array(object_value(event["stats"]).get("entries"))
    players: dict[str, dict[str, Any]] = {}
    denied: dict[str, set[str]] = {}
    unsupported: Counter[str] = Counter()
    unbound: set[str] = set()
    for index, value in enumerate(entries):
        path = f"json:/data/findEventPMSById/stats/entries/{index}"
        with output.record(path):
            row = object_value(value)
            _player_measurement(output, row, path, teams, players, denied, unsupported, unbound)
    _stat_findings(output, unsupported, unbound)
    for native_id, measured in players.items():
        if measured and measured.get("minutes_played") != 0:
            path = "json:/data/findEventPMSById/stats/player/" + native_id
            output.emit(
                PlayerStatisticObservationV3,
                path,
                native_id,
                fixture=output.context.fixture(),
                team=output.context.reference(teams[native_id], path),
                player=output.context.reference(native_id, path),
                **measured,
            )


def _verify_player_event_scope(output: ObservationCollector, event: Mapping[str, Any]) -> None:
    subscriptions = event.get("subscriptionSubjects")
    if subscriptions is None:
        return
    subjects = object_value(subscriptions).get("updatePMSSubscriptionSubjects")
    prefix = "/fsds/changes/epmsu/event/pms/"
    fixtures = {
        path.removeprefix(prefix)
        for path in array(subjects)
        if isinstance(path, str) and path.startswith(prefix)
    }
    if fixtures and fixtures != {output.context.fixture_native_id}:
        raise ValueError("Soccerway player statistics identify a different match")


def _player_measurement(
    output: ObservationCollector,
    row: Mapping[str, Any],
    path: str,
    teams: Mapping[str, str],
    players: dict[str, dict[str, Any]],
    denied: dict[str, set[str]],
    unsupported: Counter[str],
    unbound: set[str],
) -> None:
    native_id = required_text(row.get("playerId"))
    stat = required_text(row.get("typeId"))
    if native_id not in teams:
        unbound.add(native_id)
    elif stat.casefold().replace("_", "") not in _PLAYER_METRICS:
        unsupported[stat] += 1
    else:
        parsed = measurement(output, stat, row.get("rawValue"), path, _PLAYER_METRICS)
        add_measurement(
            output,
            players.setdefault(native_id, {}),
            denied.setdefault(native_id, set()),
            parsed,
            path,
        )


def _stat_findings(
    output: ObservationCollector, unsupported: Counter[str], unbound: set[str]
) -> None:
    path = "json:/data/findEventPMSById/stats"
    if unsupported:
        output.finding(
            "STATISTIC_UNSUPPORTED",
            path,
            "Player fields lack a named contract",
            severity="WARNING",
            evidence={"source_keys": dict(unsupported)},
        )
    if unbound:
        output.finding(
            "PLAYER_ID_UNRESOLVED",
            path,
            "Statistics lack a scoped lineup player",
            severity="WARNING",
            evidence={"source_ids": sorted(unbound)},
        )
