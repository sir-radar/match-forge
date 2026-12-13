"""Link every stored identity of a club that already has a linked team.

An unlinked team takes the club of a linked team when the shared identity rule
``same-identity-v1`` (``football.identity.evidence``) proves the two are one team: a
merge in force, or settled duplicate fixtures on the same side. The rivalry part is
only which teams are anchors (a club's linked teams) and the club's facts (country,
names, whether the team has played the club). Evidence for more than one club links
nothing; both cases are reported so a person can link the team in Admin. Admin
decisions are never changed. Links spread from team to team until nothing new is
found, so a later merge or duplicate is picked up by the next maintenance pass.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.identity.countries import club_country_keys, country_keys
from football.identity.decisions import Basis, Decision, Outcome
from football.identity.evidence import (
    RULE,
    IdentityGraph,
    Target,
    load_graph,
    same_team,
    still_supported,
    team_countries,
)
from football.rivalries.bindings import binding_event

METHOD = "SAME_IDENTITY"


@dataclass(frozen=True)
class ClubFacts:
    country: str
    names: frozenset[str]


@dataclass(frozen=True)
class Link:
    club_key: str
    team_id: UUID
    evidence: Mapping[str, Any]


@dataclass
class IdentitySummary:
    linked: int = 0
    unlinked: int = 0
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    held: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": RULE,
            "linked": self.linked,
            "unlinked": self.unlinked,
            "conflicts": self.conflicts[:50],
            "conflict_count": len(self.conflicts),
            "held": self.held[:50],
            "held_count": len(self.held),
        }


def link_same_identities(connection: Connection[Any], actor: str) -> IdentitySummary:
    """Retire links whose proof is gone, then spread the rest. Caller owns the transaction."""
    summary = IdentitySummary()
    graph = load_graph(connection)
    active, rejected = _load_bindings(connection)
    summary.unlinked = _retire_unsupported(connection, actor, graph, active)
    clubs = {
        key: ClubFacts(country, frozenset(names))
        for key, country, names in connection.execute(
            "SELECT club_key,country,normalized_aliases FROM football.rivalry_clubs"
        )
    }
    while True:
        candidates = _candidates(graph, active)
        countries = team_countries(connection, candidates)
        met = _met(connection, candidates, active)
        links: list[Link] = []
        summary.conflicts, summary.held = [], []
        for team_id in sorted(candidates, key=str):
            keys = frozenset().union(*(country_keys(c) for c in countries.get(team_id, ())))
            decisions = _club_decisions(graph, team_id, active, clubs, keys, met)
            found = {club: d for club, d in decisions.items() if d.outcome is Outcome.RESOLVED}
            if len(found) > 1:
                summary.conflicts.append({"team_id": str(team_id), "club_keys": sorted(found)})
            elif found:
                [(club_key, decision)] = found.items()
                if (club_key, team_id) not in rejected:
                    links.append(Link(club_key, team_id, decision.evidence))
            else:
                summary.held.extend(
                    {"team_id": str(team_id), "club_key": club_key, "reason": decision.reason}
                    for club_key, decision in sorted(decisions.items())
                    if decision.outcome is Outcome.AMBIGUOUS and (club_key, team_id) not in rejected
                )
        for link in links:
            _link(connection, actor, link)
            active[link.team_id] = link.club_key
        summary.linked += len(links)
        if not links:
            return summary


def _candidates(graph: IdentityGraph, active: Mapping[UUID, str]) -> set[UUID]:
    """Unlinked teams with any evidence that they are a linked team."""
    return {
        team_id
        for team_id in graph.merges.keys() | graph.fixtures.keys()
        if team_id not in active and any(other in active for other in graph.neighbours(team_id))
    }


def _club_decisions(
    graph: IdentityGraph,
    team_id: UUID,
    active: Mapping[UUID, str],
    clubs: Mapping[str, ClubFacts],
    team_keys: frozenset[str],
    met: set[tuple[UUID, str]],
) -> dict[str, Decision]:
    """The shared rule's answer for each club a neighbour of the team is linked to.
    A merge outranks fixtures across clubs, as it does for one."""
    anchors: dict[str, set[UUID]] = {}
    for other in graph.neighbours(team_id):
        if other in active:
            anchors.setdefault(active[other], set()).add(other)
    decisions = {
        club_key: same_team(
            graph,
            team_id,
            Target(
                club_key,
                frozenset(members),
                club_country_keys(clubs[club_key].country),
                clubs[club_key].names,
                (team_id, club_key) in met,
            ),
            team_keys,
        )
        for club_key, members in anchors.items()
    }
    merged = {k: d for k, d in decisions.items() if d.basis is Basis.TEAM_MERGE}
    return merged or decisions


def _load_bindings(
    connection: Connection[Any],
) -> tuple[dict[UUID, str], set[tuple[str, UUID]]]:
    active: dict[UUID, str] = {}
    rejected: set[tuple[str, UUID]] = set()
    for club_key, team_id, status in connection.execute(
        "SELECT club_key,team_id,status FROM football.rivalry_team_bindings"
    ):
        if status == "ACTIVE":
            active[team_id] = club_key
        else:
            rejected.add((club_key, team_id))
    return active, rejected


def _retire_unsupported(
    connection: Connection[Any],
    actor: str,
    graph: IdentityGraph,
    active: dict[UUID, str],
) -> int:
    """Remove links whose merge was reversed or whose linked team lost its own link."""
    links = connection.execute(
        "SELECT team_id,club_key,evidence FROM football.rivalry_team_bindings "
        "WHERE status='ACTIVE' AND method='SAME_IDENTITY'"
    ).fetchall()
    retired = 0
    while True:
        stale = [
            (team_id, club_key)
            for team_id, club_key, proof in links
            if team_id in active
            and not still_supported(
                graph,
                team_id,
                proof,
                active.get(UUID(proof["anchor_team_id"])) == club_key,
            )
        ]
        if not stale:
            return retired
        for team_id, club_key in stale:
            connection.execute(
                "DELETE FROM football.rivalry_team_bindings WHERE club_key=%s AND team_id=%s",
                (club_key, team_id),
            )
            binding_event(connection, (club_key, team_id), "UNBOUND_STALE", actor, {"rule": RULE})
            del active[team_id]
            retired += 1


def _met(
    connection: Connection[Any], team_ids: set[UUID], active: Mapping[UUID, str]
) -> set[tuple[UUID, str]]:
    """Candidates that played a linked team, with that team's club: never the same club."""
    if not team_ids:
        return set()
    return {
        (team_id, active[opponent])
        for team_id, opponent in connection.execute(
            """SELECT home_team_id, away_team_id FROM football.product_fixtures
               WHERE home_team_id = ANY(%(teams)s) AND away_team_id = ANY(%(linked)s)
               UNION
               SELECT away_team_id, home_team_id FROM football.product_fixtures
               WHERE away_team_id = ANY(%(teams)s) AND home_team_id = ANY(%(linked)s)""",
            {"teams": list(team_ids), "linked": list(active)},
        )
    }


def _link(connection: Connection[Any], actor: str, link: Link) -> None:
    connection.execute(
        "INSERT INTO football.rivalry_team_bindings "
        "(club_key,team_id,status,method,evidence,decided_by) "
        "VALUES (%s,%s,'ACTIVE','SAME_IDENTITY',%s,%s)",
        (link.club_key, link.team_id, Jsonb(dict(link.evidence)), actor),
    )
    binding_event(connection, (link.club_key, link.team_id), "BOUND", actor, link.evidence)
