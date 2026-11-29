"""Fact-derived competition hierarchy, context and cross-tier features (V3 M09).

Built from an M03 point-in-time fact set only, so every input was known before the
cutoff, and never from the candidates these features feed:

- connectivity: competitions are linked when a team plays in both; a competition's
  relative strength is identifiable only inside its connected component, and the
  number of bridging teams measures how well;
- shrinkage: a competition's goal rate is shrunk toward its parent (country) mean
  with an empirical-Bayes weight k, so thin competitions borrow strength;
- ablation: features are grouped (connectivity, shrinkage) so M10 can remove each
  group in time-valid ablations.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from football.contracts.source import canonical_json_bytes
from football.forecasting.family_views import NO_HISTORY, OBSERVED, QualifiedFacts

CONTRACT = "competition-context-v1"
ABLATION_GROUPS = {
    "connectivity": ("component_competitions", "bridge_teams", "identifiable"),
    "shrinkage": ("matches", "raw_goal_rate", "parent_goal_rate", "shrunk_goal_rate"),
}


class ContextError(ValueError):
    """The fact set cannot support competition context."""


@dataclass(frozen=True, slots=True)
class CompetitionContext:
    competition_id: UUID
    features: Mapping[str, float | int | bool | None]
    missingness: Mapping[str, str]
    manifest: Mapping[str, Any]


def _components(facts: QualifiedFacts) -> tuple[dict[UUID, UUID], dict[UUID, set[UUID]]]:
    team_competitions: dict[UUID, set[UUID]] = defaultdict(set)
    for fact in facts.facts:
        if fact.competition_id is None:
            raise ContextError("competition context needs facts loaded with competition_id")
        team_competitions[fact.home_team_id].add(fact.competition_id)
        team_competitions[fact.away_team_id].add(fact.competition_id)
    parent: dict[UUID, UUID] = {}

    def find(node: UUID) -> UUID:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for competitions in team_competitions.values():
        first, *rest = sorted(competitions, key=str)
        find(first)
        for other in rest:
            parent[find(other)] = find(first)
    root = {competition: find(competition) for competition in list(parent)}
    return root, team_competitions


def build_context(
    facts: QualifiedFacts,
    competition_id: UUID,
    parents: Mapping[UUID, str | None],
    *,
    k: float = 50.0,
) -> CompetitionContext:
    """Context features for one competition from the shared fact set."""
    root, team_competitions = _components(facts)
    features: dict[str, float | int | bool | None] = {}
    missing: dict[str, str] = {}
    if competition_id in root:
        component = {c for c, r in root.items() if r == root[competition_id]}
        bridges = sum(
            1 for comps in team_competitions.values() if competition_id in comps and len(comps) > 1
        )
        features |= {
            "component_competitions": len(component),
            "bridge_teams": bridges,
            "identifiable": len(component) > 1 and bridges > 0,
        }
        missing |= dict.fromkeys(ABLATION_GROUPS["connectivity"], OBSERVED)
    else:
        features |= dict.fromkeys(ABLATION_GROUPS["connectivity"])
        missing |= dict.fromkeys(ABLATION_GROUPS["connectivity"], NO_HISTORY)

    goals: dict[UUID, list[int]] = defaultdict(list)
    for fact in facts.facts:
        assert fact.competition_id is not None
        goals[fact.competition_id].append(fact.home_goals + fact.away_goals)
    family = parents.get(competition_id)
    pool = [g for c, values in goals.items() if parents.get(c) == family for g in values]
    everything = [g for values in goals.values() for g in values]
    reference = pool or everything
    own = goals.get(competition_id, [])
    parent_rate = sum(reference) / len(reference) if reference else None
    features["matches"] = len(own)
    features["parent_goal_rate"] = None if parent_rate is None else round(parent_rate, 6)
    missing["matches"] = OBSERVED
    missing["parent_goal_rate"] = OBSERVED if parent_rate is not None else NO_HISTORY
    if own and parent_rate is not None:
        raw = sum(own) / len(own)
        features["raw_goal_rate"] = round(raw, 6)
        features["shrunk_goal_rate"] = round((len(own) * raw + k * parent_rate) / (len(own) + k), 6)
        missing["raw_goal_rate"] = missing["shrunk_goal_rate"] = OBSERVED
    else:
        features["raw_goal_rate"] = None
        features["shrunk_goal_rate"] = features["parent_goal_rate"]
        missing["raw_goal_rate"] = NO_HISTORY
        missing["shrunk_goal_rate"] = missing["parent_goal_rate"]
    body = {"competition_id": str(competition_id), "features": features, "missingness": missing}
    manifest = {
        "contract": CONTRACT,
        "competition_id": str(competition_id),
        "parent": family,
        "shrinkage_k": k,
        "ablation_groups": {name: list(keys) for name, keys in ABLATION_GROUPS.items()},
        "football_cutoff": facts.football_cutoff.isoformat(),
        "knowledge_cutoff": facts.knowledge_cutoff.isoformat(),
        "facts_sha256": facts.sha256,
        "view_sha256": hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
    }
    return CompetitionContext(competition_id, features, missing, manifest)


PARENT_SQL = """
SELECT competition_id, COALESCE(NULLIF(geographic_scope, ''), country)
FROM football.product_competitions WHERE competition_id = ANY(%s::uuid[])
"""


def load_parents(connection: Any, competition_ids: list[UUID]) -> dict[UUID, str | None]:
    """Each competition's parent (its geographic scope or country) from competition metadata."""
    rows = connection.execute(PARENT_SQL, ([str(c) for c in competition_ids],)).fetchall()
    return {competition: scope for competition, scope in rows}
