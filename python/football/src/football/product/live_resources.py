"""Provider-neutral live event and match-statistic projections."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from football.contracts.observations import UNPLAYED_STATUSES
from football.contracts.source import canonical_json_bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveUpdate:
    """Bound fixture facts with a qualified global match clock, not an HTTP clock."""

    provider: str
    status: str
    home_score: int | None
    away_score: int | None
    minute: int | None
    added_time: int | None
    source_updated_at: datetime | None
    known_by: datetime | None  # Conservative bound, not a substituted football timestamp.
    # Another independent provider retains these same facts (set by the store).
    corroborated: bool = False
    provider_match_id: str | None = None
    live_score_pairs_agree: bool = False


# Live providers in default preference order. Preference only breaks ties
# between otherwise equivalent evidence from different providers; a source clock,
# a match clock or a score that cannot go back always decides first (#505).
LIVE_PROVIDER_PREFERENCE = ("soccerway", "fotmob", "pitchapi", "soccervital", "btfscores")
# Providers that publish one upstream feed never corroborate each other. Soccerway and
# Flashscore are one Livesport feed; SoccerVital republishes API-Football under
# API-Football's own match and team IDs; BTFStats and BTFScores are one BTF network feed.
SAME_FEED = frozenset({"soccerway", "flashscore"})
FEEDS = (
    SAME_FEED,
    frozenset({"api_football", "soccervital"}),
    frozenset({"btfscores", "btfstats"}),
)
# Provider clocks and MatchForge receipts are compared across providers only
# beyond this margin (source clocks seen 6-16 s behind receipt, #492).
CROSS_PROVIDER_SKEW = timedelta(seconds=30)
_IN_PLAY = frozenset({"LIVE", "HALF_TIME"})
_TERMINAL = frozenset({"FINISHED", "CANCELLED", "ABANDONED", "AWARDED"})


def independent_providers(first: str, second: str) -> bool:
    """Whether two providers' agreement is corroboration rather than one feed twice."""
    return bool(first and second) and second not in feed_family(first)


def feed_family(provider: str) -> list[str]:
    """The provider and every other provider that publishes the same upstream feed."""
    return sorted(next((feed for feed in FEEDS if provider in feed), {provider}))


def _football_clock_order(current: LiveUpdate, incoming: LiveUpdate) -> int | None:
    if current.minute is None or incoming.minute is None:
        return None
    if current.minute != incoming.minute:
        return 1 if incoming.minute > current.minute else -1
    if current.added_time is None or incoming.added_time is None:
        return None
    return (incoming.added_time > current.added_time) - (incoming.added_time < current.added_time)


def _live_facts(update: LiveUpdate) -> tuple[object, ...]:
    return update.status, update.home_score, update.away_score, update.minute, update.added_time


def _source_clock_order(current: LiveUpdate, incoming: LiveUpdate) -> int | None:
    if current.provider and current.provider != incoming.provider:
        return None
    old, new = _valid_source_clock(current), _valid_source_clock(incoming)
    if old is not None and new is not None:
        return (new > old) - (new < old)
    # Retained acquisition or a canonical receipt bounds when those facts could change.
    # It is never substituted for a missing provider update timestamp.
    if old is not None and incoming.known_by is not None and incoming.known_by < old:
        return -1
    if new is not None and current.known_by is not None and new > current.known_by:
        return 1
    return None


def _valid_source_clock(update: LiveUpdate) -> datetime | None:
    value = update.source_updated_at
    if value is None or update.known_by is None or value > update.known_by:
        return None
    return value


def live_update_order(
    current: LiveUpdate, incoming: LiveUpdate
) -> Literal["NEWER", "SAME", "STALE", "CONFLICT", "UNORDERED"]:
    """Order proven updates; lifecycle/identity/authority owners still approve writes.

    Re-fetching an unchanged body does not change its original knowledge time.
    Added time remains separate: 45+8 precedes global match minute 46.
    """
    source = _source_clock_order(current, incoming)
    if source == 1:
        return "NEWER"
    if source == -1:
        return "STALE"
    if source == 0:
        if _same_clock_soccerway_goal(current, incoming):
            return "NEWER"
        return "SAME" if _live_facts(current) == _live_facts(incoming) else "CONFLICT"
    # The match clock orders play; an explicit half-time phase change has no clock.
    # Another provider's later minute never takes a goal back on its own.
    football = _football_clock_order(current, incoming) or _half_time_phase_order(current, incoming)
    cross = _cross_provider(current, incoming)
    if football and not (cross and football > 0 and _score_regresses(current, incoming)):
        return "NEWER" if football > 0 else "STALE"
    if _live_facts(current) == _live_facts(incoming):
        return "SAME"
    if cross:
        return _cross_provider_order(current, incoming)
    return _unclocked_order(current, incoming)


def _same_clock_soccerway_goal(current: LiveUpdate, incoming: LiveUpdate) -> bool:
    """Soccerway can publish a goal before its source clock changes."""
    same_match = (
        current.provider == incoming.provider == "soccerway"
        and current.provider_match_id is not None
        and current.provider_match_id == incoming.provider_match_id
    )
    later_evidence = (
        current.known_by is not None
        and incoming.known_by is not None
        and current.known_by < incoming.known_by
    )
    return (
        same_match
        and later_evidence
        and incoming.live_score_pairs_agree
        and not current.corroborated
        and current.status == incoming.status == "LIVE"
        and _advances(current, incoming)
        and not _score_regresses(current, incoming)
    )


def _unclocked_order(
    current: LiveUpdate, incoming: LiveUpdate
) -> Literal["NEWER", "CONFLICT", "UNORDERED"]:
    """One provider's (or a sourceless canonical state's) facts that no clock orders."""
    if incoming.status == "FINISHED" and current.status not in _TERMINAL:
        return "NEWER"
    if current.status == "SCHEDULED" and incoming.status in {"LIVE", "HALF_TIME"}:
        return "NEWER"
    if _unplayed_lifecycle_order(current, incoming):
        return "NEWER"
    if _first_known_score(current, incoming):
        return "NEWER"
    if (
        current.minute is not None
        and incoming.minute == current.minute
        and current.added_time == incoming.added_time
    ):
        return "CONFLICT"
    return "UNORDERED"


def _cross_provider(current: LiveUpdate, incoming: LiveUpdate) -> bool:
    return bool(current.provider) and current.provider != incoming.provider


def _cross_provider_order(
    current: LiveUpdate, incoming: LiveUpdate
) -> Literal["NEWER", "STALE", "CONFLICT", "UNORDERED"]:
    """Order two providers' different facts that no match clock orders.

    Each state began no later than MatchForge first saw it (``known_by``) and, with
    a valid provider clock, at that clock. A provider clock that is later than
    everything known of the current state, beyond the skew margin, proves the
    incoming state newer; an incoming state known before the current one began is
    stale. A score never goes back across providers on time alone: that needs a
    newer clock from a more preferred provider against an uncorroborated state, and
    is otherwise a conflict held for review. Without a proof, a score that only
    advances is newer, and preference breaks a remaining tie.
    """
    current_began = _valid_source_clock(current) or current.known_by
    incoming_clock = _valid_source_clock(incoming)
    incoming_upper = incoming_clock or incoming.known_by
    current_clock = _valid_source_clock(current)
    if current_clock and incoming_upper and incoming_upper < current_clock - CROSS_PROVIDER_SKEW:
        return "STALE"
    proven = bool(
        incoming_clock and current_began and incoming_clock > current_began + CROSS_PROVIDER_SKEW
    )
    if _score_regresses(current, incoming):
        if proven and _preferred(incoming, current) and not current.corroborated:
            return "NEWER"
        return "CONFLICT"
    if proven or _advances(current, incoming):
        return "NEWER"
    # Equivalent evidence: both in play, the incoming one carrying its own clock.
    tie = incoming_clock is not None and {current.status, incoming.status} <= _IN_PLAY
    return "NEWER" if tie and _preferred(incoming, current) else "UNORDERED"


def _score_regresses(current: LiveUpdate, incoming: LiveUpdate) -> bool:
    if None in (current.home_score, current.away_score, incoming.home_score, incoming.away_score):
        return False
    return bool(
        (incoming.home_score or 0) < (current.home_score or 0)
        or (incoming.away_score or 0) < (current.away_score or 0)
    )


def _advances(current: LiveUpdate, incoming: LiveUpdate) -> bool:
    """A strictly higher score, or a match that is now over without losing a goal."""
    if incoming.status == "FINISHED" and current.status not in _TERMINAL:
        return True
    if current.status == "SCHEDULED" and incoming.status in _IN_PLAY:
        return True
    if current.status not in _IN_PLAY or incoming.status not in _IN_PLAY:
        return False
    if incoming.home_score is None or incoming.away_score is None:
        return False
    if current.home_score is None or current.away_score is None:
        return True
    # Called only when no side went back, so any difference is an advance.
    return (incoming.home_score, incoming.away_score) != (current.home_score, current.away_score)


def _preferred(first: LiveUpdate, second: LiveUpdate) -> bool:
    """Whether ``first``'s provider ranks before ``second``'s in live preference."""
    rank = {code: index for index, code in enumerate(LIVE_PROVIDER_PREFERENCE)}
    unranked = len(LIVE_PROVIDER_PREFERENCE)
    return rank.get(first.provider, unranked) < rank.get(second.provider, unranked)


SECOND_HALF_START_MINUTE = 45


def _half_time_phase_order(current: LiveUpdate, incoming: LiveUpdate) -> int | None:
    """Order one provider's explicit half-time marker against its own live clock.

    HT carries no match clock, so the minute rule cannot order 45'/46' against it.
    The same provider's explicit phase change is ordered by when MatchForge first
    observed each body (`known_by`); a re-fetched old body keeps its first time, so
    a cached HT cannot overtake a second-half state seen earlier. Only a clock at or
    beyond the second-half start resumes play after HT. Half time is never inferred
    from elapsed time, and other providers stay unordered.
    """
    phases = {current.status, incoming.status}
    if phases != {"LIVE", "HALF_TIME"} or not current.provider:
        return None
    if current.provider != incoming.provider:
        return None
    if current.known_by is None or incoming.known_by is None:
        return None
    if incoming.known_by < current.known_by:
        return -1
    resumes = incoming.minute is not None and incoming.minute >= SECOND_HALF_START_MINUTE
    if incoming.known_by > current.known_by and (incoming.status == "HALF_TIME" or resumes):
        return 1
    return None


def _unplayed_lifecycle_order(current: LiveUpdate, incoming: LiveUpdate) -> bool:
    """One provider match's later report moves an unplayed match to another unplayed state.

    Postponement, rescheduling and cancellation carry no clock in FotMob listings,
    so they stayed unordered (#521). As for half time, the same native match's
    bodies are ordered by when MatchForge first observed each, so a re-fetched old
    body cannot overtake a newer one.
    """
    return (
        bool(current.provider)
        and current.provider == incoming.provider
        and current.provider_match_id is not None
        and current.provider_match_id == incoming.provider_match_id
        and current.status in UNPLAYED_STATUSES
        and incoming.status in UNPLAYED_STATUSES
        and current.known_by is not None
        and incoming.known_by is not None
        and current.known_by < incoming.known_by
    )


def _first_known_score(current: LiveUpdate, incoming: LiveUpdate) -> bool:
    """A verified score may fill a live fixture that has none yet.

    Reached only when no provider or football clock orders the two states. A
    missing score is not a fact (never 0-0), so there is nothing for the first
    score to contradict. Once any score is held, a different one still needs a
    clock to replace it, and a score never fills a fixture that is not in play.
    """
    return (
        current.home_score is None
        and current.away_score is None
        and incoming.home_score is not None
        and incoming.away_score is not None
        and current.status in {"LIVE", "HALF_TIME"}
        and incoming.status in {"LIVE", "HALF_TIME"}
    )


def normalize_events(
    provider: str,
    provider_match_id: str,
    payload: Mapping[str, Any] | list[Any],
    *,
    home_provider_team_id: str,
    away_provider_team_id: str,
) -> dict[str, Any]:
    rows = _event_rows(provider, payload)
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        event = _normalize_event(
            provider,
            provider_match_id,
            row,
            home_provider_team_id,
            away_provider_team_id,
        )
        if event is not None and event["id"] not in seen:
            seen.add(event["id"])
            events.append(event)
    return {"events": events}


def normalize_statistics(provider: str, payload: Mapping[str, Any] | list[Any]) -> dict[str, Any]:
    statistics: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for period, row in _stat_rows(provider, payload):
        original = _text(row.get("key"))
        metric = _metric_key(original)
        if metric is None or (period, metric) in seen:
            continue
        home, away = _stat_values(provider, row)
        if home is None and away is None:
            continue
        seen.add((period, metric))
        statistics.append(
            {
                "metric": metric,
                "label": _text(row.get("title")) or metric.replace("_", " ").title(),
                "period": period,
                "home": home,
                "away": away,
                "unit": "percent" if metric == "possession" else "number",
                "original_field": original,
                "available": True,
            }
        )
    return {"statistics": statistics}


def _event_rows(provider: str, payload: Mapping[str, Any] | list[Any]) -> list[Mapping[str, Any]]:
    values: Any
    if isinstance(payload, list):
        values = payload
    elif provider == "fotmob":
        nested = payload.get("events")
        values = nested.get("events") if isinstance(nested, Mapping) else nested
    else:
        values = payload.get("events")
    return [row for row in values or [] if isinstance(row, Mapping)]


def _normalize_event(
    provider: str,
    match_id: str,
    row: Mapping[str, Any],
    home_team_id: str,
    away_team_id: str,
) -> dict[str, Any] | None:
    raw_type = _text(row.get("type" if provider == "fotmob" else "event_type"))
    card = _text(row.get("card"))
    event_type = _event_type(raw_type, card)
    if event_type is None:
        return None
    shootout = bool(row.get("isPenaltyShootoutEvent")) or "shootout" in raw_type.casefold()
    if shootout:
        return None
    player = row.get("player")
    player_map = player if isinstance(player, Mapping) else {}
    player_id = _text(player_map.get("id") or row.get("playerId")) or None
    player_name = _text(player_map.get("name") or row.get("fullName") or row.get("nameStr")) or None
    minute = _integer(row.get("time" if provider == "fotmob" else "minute"), 180)
    added = _integer(row.get("overloadTime" if provider == "fotmob" else "minute_added"), 30)
    if provider == "fotmob":
        provider_team_id = home_team_id if bool(row.get("isHome")) else away_team_id
    elif provider == "soccervital":
        side_raw = _text(row.get("side") or row.get("team_side")).upper()
        provider_team_id = (
            home_team_id if side_raw == "HOME" else away_team_id if side_raw == "AWAY" else ""
        )
    else:
        provider_team_id = _text(row.get("team_id"))
    side = (
        "HOME"
        if provider_team_id == home_team_id
        else "AWAY"
        if provider_team_id == away_team_id
        else None
    )
    provider_event_id = _text(row.get("eventId" if provider == "fotmob" else "id"))
    if not provider_event_id:
        stable_facts = {
            "match_id": match_id,
            "type": raw_type,
            "card": card,
            "period": row.get("period"),
            "minute": minute,
            "added_time": added,
            "team_id": provider_team_id,
            "player_id": player_id,
            "player_name": player_name,
            "own_goal": row.get("ownGoal" if provider == "fotmob" else "is_own_goal"),
            "penalty": row.get("isPenalty" if provider == "fotmob" else "is_penalty"),
            "disallowed": row.get("disallowed"),
        }
        provider_event_id = hashlib.sha256(
            canonical_json_bytes(stable_facts, ensure_ascii=True)
        ).hexdigest()[:24]
    disallowed = event_type == "DISALLOWED_GOAL" or bool(row.get("disallowed"))
    return {
        "id": f"{provider}:{provider_event_id}",
        "provider_event_id": provider_event_id,
        "type": event_type,
        "team_side": side,
        "provider_team_id": provider_team_id or None,
        "player_id": player_id,
        "player_name": player_name,
        "minute": minute,
        "added_time": added,
        "period": _text(row.get("period")) or None,
        "own_goal": bool(row.get("ownGoal" if provider == "fotmob" else "is_own_goal")),
        "penalty": bool(row.get("isPenalty" if provider == "fotmob" else "is_penalty")),
        "disallowed": disallowed,
    }


def _event_type(value: str, card: str) -> str | None:
    label = f"{value} {card}".casefold().replace("_", "")
    if "missed" in label and "pen" in label:
        return "MISSED_PENALTY"
    if "disallowed" in label or "cancelledgoal" in label:
        return "DISALLOWED_GOAL"
    if "goal" in label:
        return "GOAL"
    if "red" in label:
        return "RED_CARD"
    if "yellow" in label or "card" in label:
        return "YELLOW_CARD"
    if "substitution" in label or label.strip() == "sub":
        return "SUBSTITUTION"
    if "var" in label:
        return "VAR"
    return None


def _stat_rows(
    provider: str, payload: Mapping[str, Any] | list[Any]
) -> list[tuple[str, Mapping[str, Any]]]:
    if not isinstance(payload, Mapping):
        return []
    periods = payload.get("Periods" if provider == "fotmob" else "periods")
    if provider == "fotmob":
        return _fotmob_stat_rows(periods)
    return _pitchapi_stat_rows(periods)


def _fotmob_stat_rows(periods: Any) -> list[tuple[str, Mapping[str, Any]]]:
    if not isinstance(periods, Mapping):
        return []
    result: list[tuple[str, Mapping[str, Any]]] = []
    for name, period in periods.items():
        if not isinstance(period, Mapping):
            continue
        for group in period.get("stats") or []:
            if isinstance(group, Mapping):
                result.extend(
                    (_period(str(name)), row)
                    for row in group.get("stats") or []
                    if isinstance(row, Mapping)
                )
    return result


def _pitchapi_stat_rows(periods: Any) -> list[tuple[str, Mapping[str, Any]]]:
    if not isinstance(periods, Sequence):
        return []
    result: list[tuple[str, Mapping[str, Any]]] = []
    for period in periods:
        if not isinstance(period, Mapping):
            continue
        name = _period(_text(period.get("period") or period.get("title")))
        for group in period.get("groups") or []:
            if isinstance(group, Mapping):
                result.extend(
                    (name, row) for row in group.get("items") or [] if isinstance(row, Mapping)
                )
    return result


def _metric_key(value: str) -> str | None:
    compact = re.sub(r"[^a-z0-9]", "", value.casefold())
    aliases = {
        "ballpossesion": "possession",
        "ballpossession": "possession",
        "possession": "possession",
        "totalshots": "total_shots",
        "shotsontarget": "shots_on_target",
        "expectedgoals": "expected_goals",
        "corners": "corners",
        "fouls": "fouls",
        "foulscommitted": "fouls",
        "yellowcards": "yellow_cards",
        "redcards": "red_cards",
        "bigchance": "big_chances",
        "bigchances": "big_chances",
        "keepersaves": "saves",
        "saves": "saves",
    }
    return aliases.get(compact)


def _stat_values(provider: str, row: Mapping[str, Any]) -> tuple[float | None, float | None]:
    if provider == "fotmob":
        values = row.get("stats")
        if isinstance(values, Sequence) and len(values) >= 2:
            return _number(values[0]), _number(values[1])
        return None, None
    return _number(row.get("home")), _number(row.get("away"))


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.match(r"^\s*(-?\d+(?:\.\d+)?)", value)
        if match:
            return float(match.group(1))
    return None


def _integer(value: Any, maximum: int) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 <= value <= maximum:
        return value
    if isinstance(value, str):
        match = re.match(r"^(\d+)", value.strip())
        if match and int(match.group(1)) <= maximum:
            return int(match.group(1))
    return None


def _period(value: str) -> str:
    compact = re.sub(r"[^a-z0-9]", "", value.casefold())
    return {"all": "FULL_MATCH", "firsthalf": "FIRST_HALF", "secondhalf": "SECOND_HALF"}.get(
        compact, value.upper() or "FULL_MATCH"
    )


def _text(value: Any) -> str:
    if isinstance(value, (str, int)):
        return str(value).strip()
    return ""
