"""Link every stored identity of a club that already has a linked team.

Rule ``same-identity-v1``. Providers create several canonical teams for one club
("SS Lazio", "Lazio"), and fixtures keep the team they were written with, so a
club needs all of them linked. An unlinked team takes the club of a linked team
when MatchForge has already decided that both are one club:

* ``TEAM_MERGE``: a merge decision in force joins the two teams;
* ``RESOLVED_FIXTURES``: the two teams stand on the same side of fixtures that
  Resolve Duplicates settled as one match, at least twice, or once when the
  team's name also agrees with the linked team's or the club's.

Fixture evidence never links a women's, youth or reserve side to a senior team, a
team whose known country contradicts the club's, a team that has played the club,
or a pair whose merge was reversed. Evidence for more than one club links nothing.
Both are reported, so a person can link the team in Admin. Admin decisions are
never changed. Links spread from team to team until nothing new is found, so a
later merge or duplicate is picked up by the next maintenance pass without anyone
editing the rivalry.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name, similar_names, team_category
from football.rivalries.bindings import (
    SQUAD_MARKER,
    Team,
    add_team_countries,
    binding_event,
    club_country_keys,
    country_keys,
)

RULE = "same-identity-v1"
METHOD = "SAME_IDENTITY"
MIN_SHARED_FIXTURES = 2


@dataclass(frozen=True)
class SharedFixtures:
    """Matches settled as one event in which two teams stood on the same side."""

    count: int
    fixture_id: UUID


@dataclass
class IdentityEvidence:
    merges: dict[UUID, dict[UUID, UUID]]  # team -> merged team -> decision
    fixtures: dict[UUID, dict[UUID, SharedFixtures]]
    names: dict[UUID, str]


@dataclass(frozen=True)
class ClubFacts:
    country: str
    names: frozenset[str]


@dataclass
class Proofs:
    """Clubs a team is proven to be, and clubs whose evidence was refused, with why."""

    found: dict[str, dict[str, Any]] = field(default_factory=dict)
    held: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Link:
    club_key: str
    team_id: UUID
    evidence: dict[str, Any]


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
    evidence = _load_evidence(connection)
    active, rejected = _load_bindings(connection)
    summary.unlinked = _retire_unsupported(connection, actor, evidence, active)
    clubs = {
        key: ClubFacts(country, frozenset(names))
        for key, country, names in connection.execute(
            "SELECT club_key,country,normalized_aliases FROM football.rivalry_clubs"
        )
    }
    while True:
        candidates = _neighbours(evidence, active)
        countries = _countries(connection, candidates)
        met = _met(connection, candidates, active)
        links: list[Link] = []
        summary.conflicts, summary.held = [], []
        for team_id in sorted(candidates, key=str):
            proofs = _proofs(team_id, evidence, active, countries[team_id], clubs, met)
            if len(proofs.found) > 1:
                summary.conflicts.append(
                    {"team_id": str(team_id), "club_keys": sorted(proofs.found)}
                )
            elif proofs.found:
                [(club_key, proof)] = proofs.found.items()
                if (club_key, team_id) not in rejected:
                    links.append(Link(club_key, team_id, proof))
            else:
                summary.held.extend(
                    {"team_id": str(team_id), "club_key": club_key, "reason": reason}
                    for club_key, reason in sorted(proofs.held.items())
                    if (club_key, team_id) not in rejected
                )
        for link in links:
            _link(connection, actor, link)
            active[link.team_id] = link.club_key
        summary.linked += len(links)
        if not links:
            return summary


def _neighbours(evidence: IdentityEvidence, active: Mapping[UUID, str]) -> set[UUID]:
    """Unlinked teams with any evidence that they are a linked team."""
    return {
        team_id
        for graph in (evidence.merges, evidence.fixtures)
        for team_id, others in graph.items()
        if team_id not in active and any(other in active for other in others)
    }


def _proofs(
    team_id: UUID,
    evidence: IdentityEvidence,
    active: Mapping[UUID, str],
    countries: Iterable[str],
    clubs: Mapping[str, ClubFacts],
    met: set[tuple[UUID, str]],
) -> Proofs:
    """What the evidence says this team is. A merge outranks fixtures."""
    proofs = Proofs()
    for other, decision in sorted(evidence.merges.get(team_id, {}).items(), key=str):
        if other in active:
            proofs.found.setdefault(
                active[other],
                _evidence("TEAM_MERGE", other, {"merge_decision_id": str(decision)}),
            )
    if not proofs.found:
        _prove_by_fixtures(proofs, team_id, evidence, active, countries, clubs, met)
    return proofs


def _prove_by_fixtures(
    proofs: Proofs,
    team_id: UUID,
    evidence: IdentityEvidence,
    active: Mapping[UUID, str],
    countries: Iterable[str],
    clubs: Mapping[str, ClubFacts],
    met: set[tuple[UUID, str]],
) -> None:
    known = frozenset().union(*(country_keys(country) for country in countries))
    shared: dict[str, list[tuple[int, str, UUID, UUID]]] = defaultdict(list)
    for other, event in evidence.fixtures.get(team_id, {}).items():
        if other not in active:
            continue
        if _same_squad(evidence.names[team_id], evidence.names[other]):
            shared[active[other]].append((event.count, str(other), other, event.fixture_id))
        else:
            proofs.held.setdefault(active[other], "SQUAD_SIDE")
    for club_key, events in shared.items():
        club = clubs[club_key]
        total = sum(event[0] for event in events)
        _, _, anchor, fixture_id = max(events)
        if (team_id, club_key) in met:
            proofs.held[club_key] = "PLAYED_THE_CLUB"
        elif known and not known & club_country_keys(club.country):
            proofs.held[club_key] = "COUNTRY_DIFFERS"
        elif total < MIN_SHARED_FIXTURES and not similar_names(
            {normalize_team_name(evidence.names[team_id])},
            {normalize_team_name(evidence.names[anchor]), *club.names},
        ):
            proofs.held[club_key] = "ONE_MATCH_AND_NAME_DIFFERS"
        else:
            proofs.found[club_key] = _evidence(
                "RESOLVED_FIXTURES",
                anchor,
                {"shared_fixtures": total, "sample_fixture_id": str(fixture_id)},
            )


def _evidence(basis: str, anchor: UUID, proof: dict[str, Any]) -> dict[str, Any]:
    return {"rule": RULE, "basis": basis, "anchor_team_id": str(anchor), **proof}


def _same_squad(left: str, right: str) -> bool:
    return team_category(left) == team_category(right) and bool(SQUAD_MARKER.search(left)) == bool(
        SQUAD_MARKER.search(right)
    )


def _load_evidence(connection: Connection[Any]) -> IdentityEvidence:
    merges: dict[UUID, dict[UUID, UUID]] = defaultdict(dict)
    reversed_pairs: set[frozenset[UUID]] = set()
    for absorbed, survivor, disposition, decision in connection.execute(
        """SELECT DISTINCT ON (absorbed_team_id)
                  absorbed_team_id, survivor_team_id, disposition, decision_id
           FROM football.product_team_merge_decisions
           ORDER BY absorbed_team_id, decided_at DESC, decision_id DESC"""
    ):
        if disposition == "MERGED":
            merges[absorbed][survivor] = decision
            merges[survivor][absorbed] = decision
        else:
            reversed_pairs.add(frozenset((absorbed, survivor)))
    fixtures: dict[UUID, dict[UUID, SharedFixtures]] = defaultdict(dict)
    for team_id, other, count, fixture_id in connection.execute(
        """SELECT side.member_team, side.representative_team, count(*),
                  (array_agg(m.fixture_id ORDER BY m.kickoff_at DESC, m.fixture_id))[1]
           FROM football.fixture_identity_resolutions r
           JOIN football.product_fixtures m ON m.fixture_id = r.member_fixture_id
           JOIN football.product_fixtures p ON p.fixture_id = r.representative_fixture_id
           CROSS JOIN LATERAL (VALUES (m.home_team_id, p.home_team_id),
                                      (m.away_team_id, p.away_team_id))
               side(member_team, representative_team)
           WHERE r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
             AND side.member_team <> side.representative_team
           GROUP BY side.member_team, side.representative_team"""
    ):
        if frozenset((team_id, other)) in reversed_pairs:
            continue
        for left, right in ((team_id, other), (other, team_id)):
            seen = fixtures[left].get(right)
            fixtures[left][right] = SharedFixtures(
                count + (seen.count if seen else 0), seen.fixture_id if seen else fixture_id
            )
    names = dict(connection.execute("SELECT team_id,name FROM football.product_teams").fetchall())
    return IdentityEvidence(merges, fixtures, names)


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
    evidence: IdentityEvidence,
    active: dict[UUID, str],
) -> int:
    """Remove links whose merge was reversed or whose linked team lost its own link.

    Deleted duplicate fixtures do not count: governed cleanup removes settled copies,
    and that never makes the two teams different clubs.
    """
    links = [
        (team_id, club_key, proof)
        for team_id, club_key, proof in connection.execute(
            "SELECT team_id,club_key,evidence FROM football.rivalry_team_bindings "
            "WHERE status='ACTIVE' AND method='SAME_IDENTITY'"
        )
    ]
    retired = 0
    while True:
        stale = [
            (team_id, club_key)
            for team_id, club_key, proof in links
            if team_id in active and not _supported(team_id, club_key, proof, evidence, active)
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


def _supported(
    team_id: UUID,
    club_key: str,
    proof: Mapping[str, Any],
    evidence: IdentityEvidence,
    active: Mapping[UUID, str],
) -> bool:
    anchor = UUID(proof["anchor_team_id"])
    if active.get(anchor) != club_key:
        return False
    return proof["basis"] != "TEAM_MERGE" or anchor in evidence.merges.get(team_id, {})


def _countries(connection: Connection[Any], team_ids: set[UUID]) -> dict[UUID, set[str]]:
    teams = {team_id: Team(team_id) for team_id in team_ids}
    if teams:
        add_team_countries(connection, teams)
    return {team_id: team.countries for team_id, team in teams.items()}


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
        (link.club_key, link.team_id, Jsonb(link.evidence), actor),
    )
    binding_event(connection, (link.club_key, link.team_id), "BOUND", actor, link.evidence)
