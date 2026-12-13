"""Whether two stored team IDs are one team, from decisions MatchForge already made.

Rule ``same-identity-v1`` (introduced in PR #1235 for derby links, shared since). Providers create
several canonical teams for one club ("SS Lazio", "Lazio"), and fixtures keep the team
they were written with. A team is the same team as an anchor when:

* ``TEAM_MERGE``: a merge decision in force joins the two; or
* ``RESOLVED_FIXTURES``: both stand on the same side of fixtures that Resolve Duplicates
  settled as one match, at least twice, or once when the names also agree.

Fixture evidence is held, never used, when the two are different kinds of side
(women's, youth, reserve), when the team's known country contradicts the target's, when
the team has played the target, or when a merge between them was reversed. A merge
outranks fixtures. Names alone never prove anything here.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.identity.decisions import Basis, Decision, Outcome
from football.identity.names import normalize_team_name, same_team_category, similar_names

RULE = "same-identity-v1"
MIN_SHARED_FIXTURES = 2

# The merge decision in force for every team that was ever absorbed.
MERGES_SQL = """SELECT DISTINCT ON (absorbed_team_id)
       absorbed_team_id, survivor_team_id, disposition, decision_id
FROM football.product_team_merge_decisions
ORDER BY absorbed_team_id, decided_at DESC, decision_id DESC"""
# Pairs of teams on the same side of a settled duplicate, with whether they ever met.
SETTLED_SQL = """WITH sides AS (
    SELECT side.member_team, side.representative_team, count(*) AS shared,
           (array_agg(m.fixture_id ORDER BY m.kickoff_at DESC, m.fixture_id))[1] AS sample
    FROM football.fixture_identity_resolutions r
    JOIN football.product_fixtures m ON m.fixture_id = r.member_fixture_id
    JOIN football.product_fixtures p ON p.fixture_id = r.representative_fixture_id
    CROSS JOIN LATERAL (VALUES (m.home_team_id, p.home_team_id),
                               (m.away_team_id, p.away_team_id))
        side(member_team, representative_team)
    WHERE r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND side.member_team <> side.representative_team
    GROUP BY side.member_team, side.representative_team)
SELECT s.member_team, s.representative_team, s.shared, s.sample,
       EXISTS (SELECT 1 FROM football.product_fixtures f
               WHERE (f.home_team_id, f.away_team_id)
                     IN ((s.member_team, s.representative_team),
                         (s.representative_team, s.member_team))) AS met
FROM sides s"""
TEAMS_SQL = "SELECT team_id, name FROM football.product_teams"
# A team's own country and the countries of the leagues it played in. One branch per
# side, so each uses its team index.
COUNTRIES_SQL = """SELECT t.team_id, t.country FROM football.product_teams t
WHERE t.team_id = ANY(%(teams)s) AND t.country IS NOT NULL
UNION
SELECT f.home_team_id, COALESCE(pc.geographic_scope, pc.country)
FROM football.product_fixtures f
JOIN football.product_competitions pc ON pc.competition_id = f.competition_id
WHERE f.home_team_id = ANY(%(teams)s) AND pc.competition_type = 'LEAGUE'
UNION
SELECT f.away_team_id, COALESCE(pc.geographic_scope, pc.country)
FROM football.product_fixtures f
JOIN football.product_competitions pc ON pc.competition_id = f.competition_id
WHERE f.away_team_id = ANY(%(teams)s) AND pc.competition_type = 'LEAGUE'"""


@dataclass(frozen=True, slots=True)
class SharedFixtures:
    """Settled duplicates in which two teams stood on the same side."""

    count: int
    fixture_id: UUID


@dataclass(slots=True)
class IdentityGraph:
    """Merges and settled duplicates between stored team IDs."""

    merges: dict[UUID, dict[UUID, UUID]]  # team -> merged team -> decision
    reversed_pairs: set[frozenset[UUID]]
    fixtures: dict[UUID, dict[UUID, SharedFixtures]]
    met: set[frozenset[UUID]]  # pairs that played each other
    names: dict[UUID, str]

    def neighbours(self, team: UUID) -> set[UUID]:
        return set(self.merges.get(team, {})) | set(self.fixtures.get(team, {}))


@dataclass(frozen=True, slots=True)
class Target:
    """What a team is compared with: the anchors already known to be it, and its facts.

    ``countries`` are country keys (``identity.countries``); empty means unknown.
    ``names`` are normalized names the target is known by. ``met`` says the team has
    played the target, which no single team does against itself.
    """

    key: str
    anchors: frozenset[UUID]
    countries: frozenset[str] = frozenset()
    names: frozenset[str] = frozenset()
    met: bool = False


def build_graph(
    merge_rows: Iterable[Sequence[Any]],
    settled_rows: Iterable[Sequence[Any]],
    names: Mapping[UUID, str],
) -> IdentityGraph:
    """Assemble the graph from ``MERGES_SQL`` and ``SETTLED_SQL`` rows."""
    merges: dict[UUID, dict[UUID, UUID]] = defaultdict(dict)
    reversed_pairs: set[frozenset[UUID]] = set()
    for absorbed, survivor, disposition, decision in merge_rows:
        if disposition == "MERGED":
            merges[absorbed][survivor] = decision
            merges[survivor][absorbed] = decision
        else:
            reversed_pairs.add(frozenset((absorbed, survivor)))
    fixtures: dict[UUID, dict[UUID, SharedFixtures]] = defaultdict(dict)
    met: set[frozenset[UUID]] = set()
    for team_id, other, count, fixture_id, played in settled_rows:
        pair = frozenset((team_id, other))
        if played:
            met.add(pair)
        if pair in reversed_pairs:
            continue
        for left, right in ((team_id, other), (other, team_id)):
            seen = fixtures[left].get(right)
            fixtures[left][right] = SharedFixtures(
                count + (seen.count if seen else 0), seen.fixture_id if seen else fixture_id
            )
    return IdentityGraph(merges, reversed_pairs, fixtures, met, dict(names))


def load_graph(connection: Connection[Any]) -> IdentityGraph:
    return build_graph(
        connection.execute(MERGES_SQL).fetchall(),
        connection.execute(SETTLED_SQL).fetchall(),
        dict(connection.execute(TEAMS_SQL).fetchall()),
    )


def team_countries(connection: Connection[Any], team_ids: Iterable[UUID]) -> dict[UUID, set[str]]:
    """Country labels per team: its own and those of the leagues it played in."""
    found: dict[UUID, set[str]] = defaultdict(set)
    teams = list(team_ids)
    if teams:
        for team_id, country in connection.execute(COUNTRIES_SQL, {"teams": teams}):
            found[team_id].add(country)
    return found


def same_team(
    graph: IdentityGraph, team_id: UUID, target: Target, team_country_keys: frozenset[str]
) -> Decision:
    """Whether ``team_id`` is the team ``target`` stands for, by ``same-identity-v1``."""
    subject = str(team_id)
    for anchor, decision in sorted(graph.merges.get(team_id, {}).items(), key=str):
        if anchor in target.anchors:
            return _found(subject, Basis.TEAM_MERGE, anchor, merge_decision_id=decision)
    shared = [
        (event.count, str(anchor), anchor, event.fixture_id)
        for anchor, event in graph.fixtures.get(team_id, {}).items()
        if anchor in target.anchors
    ]
    if not shared:
        return Decision("team", subject, Outcome.NO_MATCH, reason="NO_EVIDENCE", rule=RULE)
    name = graph.names.get(team_id, "")
    same_side = [item for item in shared if same_team_category(name, graph.names[item[2]])]
    if not same_side:
        return _held(subject, target, "SQUAD_SIDE")
    total = sum(item[0] for item in same_side)
    _, _, anchor, fixture_id = max(same_side)
    if target.met:
        return _held(subject, target, "PLAYED_EACH_OTHER")
    if team_country_keys and target.countries and not team_country_keys & target.countries:
        return _held(subject, target, "COUNTRY_DIFFERS")
    if total < MIN_SHARED_FIXTURES and not similar_names(
        {normalize_team_name(name)},
        {normalize_team_name(graph.names[anchor]), *target.names},
    ):
        return _held(subject, target, "ONE_MATCH_AND_NAME_DIFFERS")
    return _found(
        subject,
        Basis.RESOLVED_FIXTURES,
        anchor,
        shared_fixtures=total,
        sample_fixture_id=fixture_id,
    )


def still_supported(
    graph: IdentityGraph, team_id: UUID, proof: Mapping[str, Any], anchor_holds: bool
) -> bool:
    """Whether a link made by this rule still stands: its anchor still is the target and,
    for a merge, the merge is still in force. Deleted duplicate copies do not withdraw a
    link: governed cleanup removes settled copies, which never makes two teams differ."""
    if not anchor_holds:
        return False
    anchor = UUID(proof["anchor_team_id"])
    return proof["basis"] != Basis.TEAM_MERGE or anchor in graph.merges.get(team_id, {})


def _found(subject: str, basis: Basis, anchor: UUID, **proof: Any) -> Decision:
    evidence = {
        "rule": RULE,
        "basis": basis.value,
        "anchor_team_id": str(anchor),
        **{key: str(value) if isinstance(value, UUID) else value for key, value in proof.items()},
    }
    return Decision("team", subject, Outcome.RESOLVED, basis=basis, evidence=evidence, rule=RULE)


def _held(subject: str, target: Target, reason: str) -> Decision:
    return Decision(
        "team",
        subject,
        Outcome.AMBIGUOUS,
        reason=reason,
        evidence={"target": target.key},
        rule=RULE,
    )
