"""Bind canonical MatchForge teams to registry clubs.

Rule ``name-country-v1``: a team binds to a club when one of the team's names
(its product name, a provider alias or a canonical alias, all normalized with
``normalize_team_name``)
equals one of the club's curated aliases, and the club's country is among the
team's countries (product team, provider aliases, or league competitions it
played in; a few clubs play in a neighbour's league). A team that matches more
than one club is left unbound and reported. Admin bindings and rejections are never changed here.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.identity.countries import club_country_keys, country_keys
from football.identity.evidence import team_countries
from football.identity.names import normalize_team_name, team_category
from football.identity.resolver import IdentityResolver

RULE = "name-country-v1"


@dataclass(frozen=True)
class Club:
    club_key: str
    country: str
    normalized_aliases: frozenset[str]


@dataclass
class Team:
    team_id: UUID
    names: set[str] = field(default_factory=set)
    countries: set[str] = field(default_factory=set)
    squad_side: bool = False


@dataclass(frozen=True)
class Match:
    team_id: UUID
    club_key: str
    matched_name: str
    team_countries: tuple[str, ...]


def match_teams(
    clubs: Iterable[Club], teams: Iterable[Team]
) -> tuple[list[Match], dict[UUID, list[str]]]:
    """Return unambiguous matches and, per ambiguous team, the clubs it matched."""
    by_alias: dict[str, list[Club]] = defaultdict(list)
    for club in clubs:
        for alias in club.normalized_aliases:
            by_alias[alias].append(club)
    matches: list[Match] = []
    ambiguous: dict[UUID, list[str]] = {}
    for team in teams:
        if team.squad_side:
            continue
        found = _team_matches(team, by_alias)
        if len(found) == 1:
            matches.extend(found.values())
        elif found:
            ambiguous[team.team_id] = sorted(found)
    return matches, ambiguous


def _team_matches(team: Team, by_alias: Mapping[str, list[Club]]) -> dict[str, Match]:
    team_keys = frozenset().union(*(country_keys(country) for country in team.countries))
    found: dict[str, Match] = {}
    for name in sorted(team.names):
        for club in by_alias.get(name, ()):
            if club_country_keys(club.country) & team_keys and club.club_key not in found:
                found[club.club_key] = Match(
                    team.team_id, club.club_key, name, tuple(sorted(team.countries))
                )
    return found


@dataclass
class BindingSummary:
    bound: int = 0
    unbound_stale: int = 0
    already_decided: int = 0
    conflicts: list[dict[str, str]] = field(default_factory=list)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": RULE,
            "bound": self.bound,
            "unbound_stale": self.unbound_stale,
            "already_decided": self.already_decided,
            "conflicts": self.conflicts[:50],
            "conflict_count": len(self.conflicts),
            "ambiguous": self.ambiguous[:50],
            "ambiguous_count": len(self.ambiguous),
        }


def refresh_bindings(connection: Connection[Any], actor: str) -> BindingSummary:
    """Recompute automatic bindings in the caller's transaction."""
    clubs = _load_clubs(connection)
    aliases = frozenset().union(*(club.normalized_aliases for club in clubs))
    matches, ambiguous = match_teams(clubs, load_candidate_teams(connection, aliases))
    summary = BindingSummary(
        ambiguous=[
            {"team_id": str(team_id), "club_keys": keys} for team_id, keys in ambiguous.items()
        ]
    )
    existing = _load_bindings(connection)
    _retire_stale(connection, actor, existing, {(m.club_key, m.team_id) for m in matches}, summary)
    active_by_team = {
        team_id: club_key
        for (club_key, team_id), (status, _) in existing.items()
        if status == "ACTIVE"
    }
    for match in matches:
        _bind(connection, actor, match, existing, active_by_team, summary)
    return summary


def _load_clubs(connection: Connection[Any]) -> list[Club]:
    rows = connection.execute(
        "SELECT club_key,country,normalized_aliases FROM football.rivalry_clubs"
    ).fetchall()
    return [Club(key, country, frozenset(aliases)) for key, country, aliases in rows]


def load_candidate_teams(connection: Connection[Any], aliases: frozenset[str]) -> list[Team]:
    teams: dict[UUID, Team] = {}
    squad_sides: set[UUID] = set()
    for team_id, name in connection.execute("SELECT team_id,name FROM football.product_teams"):
        if team_category(name):
            squad_sides.add(team_id)
        normalized = normalize_team_name(name)
        if normalized in aliases:
            teams.setdefault(team_id, Team(team_id)).names.add(normalized)
    alias_list = sorted(aliases)
    for team_id, name, country in connection.execute(
        "SELECT team_id,normalized_name,country FROM football.product_team_aliases "
        "WHERE normalized_name = ANY(%(names)s)",
        {"names": alias_list},
    ):
        team = teams.setdefault(team_id, Team(team_id))
        team.names.add(name)
        if country:
            team.countries.add(country)
    for team_id, _aname, norm_name, country in IdentityResolver(
        connection
    ).active_canonical_alias_rows(normalized_names=alias_list):
        team = teams.setdefault(team_id, Team(team_id))
        team.names.add(norm_name)
        if country:
            team.countries.add(country)
    for team_id, team in teams.items():
        team.squad_side = team_id in squad_sides
    add_team_countries(connection, teams)
    return list(teams.values())


def add_team_countries(connection: Connection[Any], teams: dict[UUID, Team]) -> None:
    for team_id, countries in team_countries(connection, teams).items():
        teams[team_id].countries |= countries


def _load_bindings(connection: Connection[Any]) -> dict[tuple[str, UUID], tuple[str, str]]:
    rows = connection.execute(
        "SELECT club_key,team_id,status,method FROM football.rivalry_team_bindings"
    ).fetchall()
    return {(club_key, team_id): (status, method) for club_key, team_id, status, method in rows}


def _retire_stale(
    connection: Connection[Any],
    actor: str,
    existing: dict[tuple[str, UUID], tuple[str, str]],
    current: set[tuple[str, UUID]],
    summary: BindingSummary,
) -> None:
    for key, (status, method) in list(existing.items()):
        if method != "NAME_COUNTRY" or status != "ACTIVE" or key in current:
            continue
        connection.execute(
            "DELETE FROM football.rivalry_team_bindings WHERE club_key=%s AND team_id=%s",
            key,
        )
        binding_event(connection, key, "UNBOUND_STALE", actor, {"rule": RULE})
        del existing[key]
        summary.unbound_stale += 1


def _bind(
    connection: Connection[Any],
    actor: str,
    match: Match,
    existing: dict[tuple[str, UUID], tuple[str, str]],
    active_by_team: dict[UUID, str],
    summary: BindingSummary,
) -> None:
    key = (match.club_key, match.team_id)
    if key in existing:
        summary.already_decided += 1
        return
    if match.team_id in active_by_team:
        summary.conflicts.append(
            {
                "team_id": str(match.team_id),
                "matched_club": match.club_key,
                "bound_club": active_by_team[match.team_id],
            }
        )
        return
    evidence = {
        "rule": RULE,
        "matched_name": match.matched_name,
        "team_countries": list(match.team_countries),
    }
    connection.execute(
        "INSERT INTO football.rivalry_team_bindings "
        "(club_key,team_id,status,method,evidence,decided_by) "
        "VALUES (%s,%s,'ACTIVE','NAME_COUNTRY',%s,%s)",
        (match.club_key, match.team_id, Jsonb(evidence), actor),
    )
    binding_event(connection, key, "BOUND", actor, evidence)
    active_by_team[match.team_id] = match.club_key
    existing[key] = ("ACTIVE", "NAME_COUNTRY")
    summary.bound += 1


def binding_event(
    connection: Connection[Any],
    key: tuple[str, UUID],
    action: str,
    actor: str,
    after: Mapping[str, Any],
) -> None:
    connection.execute(
        "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
        "VALUES ('BINDING',%s,%s,%s,%s)",
        (f"{key[0]}|{key[1]}", action, actor, Jsonb(dict(after))),
    )
