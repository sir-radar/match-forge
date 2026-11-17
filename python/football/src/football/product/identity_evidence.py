"""Read-only evidence scoring for provider team and competition mappings.

A provider ID earns a recommendation only from verified canonical fixtures: the provider
team must appear at the exact kickoff of verified fixtures, on the same side, against an
opponent whose own mapping is already trusted, repeatedly and without contradiction.
Names and dates are never evidence. Scoring runs in rounds: a mapping recommended in
round N may anchor its opponents in round N+1, so every recommendation stays rooted in
mappings that were trusted before scoring started. Nothing here writes to the database;
recommendations are applied, if at all, through the Resolution Center's reviewed path.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
from typing import Any
from uuid import UUID

from psycopg import Connection

POLICY_VERSION = "ProviderMappingEvidenceV1"
MIN_SUPPORT = 3
MIN_OPPONENTS = 2
MIN_ANCHORED = 2
MAX_ROUNDS = 10
# Evidence without enough anchored matches never admits; it can only strengthen a review.
MIN_UNANCHORED_SUPPORT = 4
MIN_UNANCHORED_OPPONENTS = 3
_FIXTURE_KICKOFF_BATCH_SIZE = 256


@dataclass(frozen=True, slots=True)
class ProviderMapping:
    provider_entity_id: str
    mapping_id: UUID
    canonical_id: UUID
    trusted: bool
    current: bool
    method: str
    corroborated: bool = False  # the canonical entity holds a trusted mapping elsewhere


@dataclass(frozen=True, slots=True)
class Observation:
    provider_match_id: str
    provider_competition_id: str
    home: str
    away: str
    kickoff_at: datetime
    status: str | None
    home_score: int | None
    away_score: int | None


@dataclass(frozen=True, slots=True)
class VerifiedFixture:
    fixture_id: UUID
    competition_id: UUID
    home: UUID
    away: UUID
    kickoff_at: datetime
    status: str | None
    home_score: int | None
    away_score: int | None


@dataclass(frozen=True, slots=True)
class Support:
    provider_match_id: str
    fixture_id: UUID
    side: str
    opponent: str
    target: UUID
    anchored: bool
    competition_consistent: bool
    score_agrees: bool | None
    opponent_corroborated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_match_id": self.provider_match_id,
            "fixture_id": str(self.fixture_id),
            "side": self.side,
            "opponent_provider_id": self.opponent,
            "target": str(self.target),
            "anchored": self.anchored,
            "opponent_corroborated": self.opponent_corroborated,
            "competition_consistent": self.competition_consistent,
            "score_agrees": self.score_agrees,
        }


@dataclass(slots=True)
class Evidence:
    supports: list[Support] = field(default_factory=list)
    ambiguous: int = 0
    unmatched_anchored: int = 0


class FixtureIndex:
    """Verified fixtures by (exact kickoff, canonical team)."""

    def __init__(self, fixtures: Iterable[VerifiedFixture]) -> None:
        self._by_team: dict[tuple[datetime, UUID], list[VerifiedFixture]] = defaultdict(list)
        for fixture in fixtures:
            self._by_team[(fixture.kickoff_at, fixture.home)].append(fixture)
            self._by_team[(fixture.kickoff_at, fixture.away)].append(fixture)

    def opposite(self, kickoff_at: datetime, opponent: UUID, side: str) -> list[VerifiedFixture]:
        """Fixtures where ``opponent`` plays on the side opposite ``side`` at this kickoff."""
        return [
            item
            for item in self._by_team.get((kickoff_at, opponent), [])
            if (item.away if side == "HOME" else item.home) == opponent
        ]

    def pair(self, kickoff_at: datetime, home: UUID, away: UUID) -> list[VerifiedFixture]:
        return [
            item
            for item in self._by_team.get((kickoff_at, home), [])
            if item.home == home and item.away == away
        ]


def score_agrees(observation: Observation, fixture: VerifiedFixture) -> bool | None:
    scores = (observation.home_score, observation.away_score, fixture.home_score)
    if observation.status != "FINISHED" or fixture.status != "FINISHED" or None in scores:
        return None
    return (observation.home_score, observation.away_score) == (
        fixture.home_score,
        fixture.away_score,
    )


def collect_team_evidence(
    subject: str,
    observations: Iterable[Observation],
    index: FixtureIndex,
    anchors: Mapping[str, UUID],
    current: Mapping[str, UUID],
    competitions: Mapping[str, UUID],
    corroborated: frozenset[UUID] = frozenset(),
) -> Evidence:
    """Exact-kickoff verified fixtures that place ``subject`` opposite a known opponent."""
    evidence = Evidence()
    for observation in observations:
        side = "HOME" if observation.home == subject else "AWAY"
        opponent = observation.away if side == "HOME" else observation.home
        anchored = opponent in anchors
        opponent_team = anchors.get(opponent) or current.get(opponent)
        if opponent_team is None or opponent == subject:
            continue
        fixtures = index.opposite(observation.kickoff_at, opponent_team, side)
        if len(fixtures) > 1:
            evidence.ambiguous += 1
            continue
        if not fixtures:
            evidence.unmatched_anchored += int(anchored)
            continue
        fixture = fixtures[0]
        evidence.supports.append(
            Support(
                observation.provider_match_id,
                fixture.fixture_id,
                side,
                opponent,
                fixture.home if side == "HOME" else fixture.away,
                anchored,
                competitions.get(observation.provider_competition_id) == fixture.competition_id,
                score_agrees(observation, fixture),
                opponent_team in corroborated,
            )
        )
    return evidence


def classify(mapping: ProviderMapping, evidence: Evidence) -> dict[str, Any]:
    """ADMIT, REVIEW or REJECT one mapping from its collected evidence."""
    considered = [item for item in evidence.supports if item.anchored or item.opponent_corroborated]
    anchored = [item for item in considered if item.anchored]
    targets = Counter(item.target for item in anchored or considered)
    target = targets.most_common(1)[0][0] if targets else None
    agreeing = [item for item in considered if item.target == target]
    conflicts = len(considered) - len(agreeing)
    score_conflicts = sum(item.score_agrees is False for item in agreeing)
    summary = {
        "target_canonical_id": str(target) if target else None,
        "supporting_matches": len(agreeing),
        "anchored_matches": sum(item.anchored for item in agreeing),
        "distinct_opponents": len({item.opponent for item in agreeing}),
        "competition_consistent_matches": sum(item.competition_consistent for item in agreeing),
        "score_confirmed_matches": sum(item.score_agrees is True for item in agreeing),
        "conflicting_matches": conflicts,
        "score_conflicts": score_conflicts,
        "ambiguous_matches": evidence.ambiguous,
        "anchored_without_verified_fixture": evidence.unmatched_anchored,
        "repoints": target is not None and target != mapping.canonical_id,
    }
    decision, reason = _decide(mapping, summary)
    return {"decision": decision, "reason": reason, **summary}


def _decide(mapping: ProviderMapping, summary: Mapping[str, Any]) -> tuple[str, str]:
    if not mapping.current:
        return "REJECT", "MAPPING_CLOSED_SUPERSEDED"
    if summary["conflicting_matches"]:
        return "REJECT", "VERIFIED_FIXTURES_NAME_DIFFERENT_TEAMS"
    if summary["target_canonical_id"] is None:
        return "REVIEW", "NO_VERIFIED_FIXTURE_EVIDENCE"
    if summary["score_conflicts"]:
        return "REVIEW", "VERIFIED_FIXTURE_SCORE_CONFLICT"
    if summary["repoints"] and mapping.corroborated:
        return "REVIEW", "EVIDENCE_CONTRADICTS_CORROBORATED_CURRENT_TARGET"
    if summary["anchored_matches"] < MIN_ANCHORED:
        corroborated = (
            summary["supporting_matches"] >= MIN_UNANCHORED_SUPPORT
            and summary["distinct_opponents"] >= MIN_UNANCHORED_OPPONENTS
            and summary["competition_consistent_matches"] >= 1
        )
        return "REVIEW", (
            "STRONG_EVIDENCE_TOO_FEW_ANCHORS" if corroborated else "INSUFFICIENT_REPEATED_EVIDENCE"
        )
    strong = (
        summary["supporting_matches"] >= MIN_SUPPORT
        and summary["distinct_opponents"] >= MIN_OPPONENTS
        and summary["competition_consistent_matches"] >= 1
    )
    if not strong:
        return "REVIEW", "INSUFFICIENT_REPEATED_EVIDENCE"
    return "ADMIT", "REPOINT_TO_VERIFIED_TEAM" if summary["repoints"] else "CONFIRMS_CURRENT_TARGET"


@dataclass(frozen=True, slots=True)
class TeamScoringInputs:
    observations: Mapping[str, list[Observation]]
    index: FixtureIndex
    competitions: Mapping[str, UUID]
    current: Mapping[str, UUID]
    trusted: Mapping[str, UUID]
    corroborated: frozenset[UUID]

    def evidence(self, key: str, anchors: Mapping[str, UUID]) -> Evidence:
        return collect_team_evidence(
            key,
            self.observations.get(key, []),
            self.index,
            anchors,
            self.current,
            self.competitions,
            self.corroborated,
        )


def score_team_mappings(
    mappings: Mapping[str, list[ProviderMapping]],
    scope: Iterable[UUID],
    observations: Mapping[str, list[Observation]],
    index: FixtureIndex,
    competitions: Mapping[str, UUID],
) -> list[dict[str, Any]]:
    """Score every mapping in ``scope`` in anchored rounds; returns one record each.

    Recommendations are re-checked against the final anchor set; any that no longer hold
    are excluded and the rounds rerun, so the result is a consistent fixed point.
    """
    rows = [item for values in mappings.values() for item in values]
    inputs = TeamScoringInputs(
        observations,
        index,
        competitions,
        {item.provider_entity_id: item.canonical_id for item in rows if item.current},
        {
            item.provider_entity_id: item.canonical_id
            for item in rows
            if item.current and item.trusted
        },
        frozenset(item.canonical_id for item in rows if item.trusted or item.corroborated),
    )
    wanted = set(scope)
    targets = [item for item in rows if item.mapping_id in wanted]
    blocked: set[str] = set()
    while True:
        admitted = _admit_rounds(targets, inputs, blocked)
        anchors = {**inputs.trusted, **{key: value[0] for key, value in admitted.items()}}
        records = [_record(item, inputs, anchors, admitted) for item in targets]
        demoted = {
            item["provider_entity_id"]
            for item in records
            if item["provider_entity_id"] in admitted and item["decision"] != "ADMIT"
        }
        if not demoted:
            return sorted(records, key=lambda item: (item["decision"], item["provider_entity_id"]))
        blocked |= demoted


def _admit_rounds(
    targets: list[ProviderMapping], inputs: TeamScoringInputs, blocked: set[str]
) -> dict[str, tuple[UUID, int]]:
    admitted: dict[str, tuple[UUID, int]] = {}
    for round_number in range(1, MAX_ROUNDS + 1):
        anchors = {**inputs.trusted, **{key: value[0] for key, value in admitted.items()}}
        found = {}
        for mapping in targets:
            key = mapping.provider_entity_id
            if key in admitted or key in inputs.trusted or key in blocked:
                continue
            result = classify(mapping, inputs.evidence(key, anchors))
            if result["decision"] == "ADMIT":
                found[key] = (UUID(result["target_canonical_id"]), round_number)
        if not found:
            break
        admitted.update(found)
    return admitted


def _record(
    mapping: ProviderMapping,
    inputs: TeamScoringInputs,
    anchors: Mapping[str, UUID],
    admitted: Mapping[str, tuple[UUID, int]],
) -> dict[str, Any]:
    key = mapping.provider_entity_id
    evidence = inputs.evidence(key, anchors)
    return {
        "case_key": f"team:{mapping.mapping_id}",
        "provider_entity_id": key,
        "mapping_id": str(mapping.mapping_id),
        "current_canonical_id": str(mapping.canonical_id),
        "mapping_method": mapping.method,
        "current": mapping.current,
        "corroborated_target": mapping.corroborated,
        "round": admitted[key][1] if key in admitted else None,
        "policy_version": POLICY_VERSION,
        **classify(mapping, evidence),
        "evidence": [item.as_dict() for item in evidence.supports],
    }


def score_competition_mappings(
    provider_ids: Iterable[str],
    current: Mapping[str, ProviderMapping],
    observations: Iterable[Observation],
    index: FixtureIndex,
    teams: Mapping[str, UUID],
) -> list[dict[str, Any]]:
    """Score provider competitions by the verified fixtures their anchored pairs land in.

    ``teams`` holds only trusted (or already recommended) team identities, so both teams
    of every counted match are independently anchored.
    """
    wanted = set(provider_ids)
    landed: dict[str, list[tuple[Observation, VerifiedFixture]]] = defaultdict(list)
    for observation in observations:
        if observation.provider_competition_id not in wanted:
            continue
        home, away = teams.get(observation.home), teams.get(observation.away)
        if home is None or away is None:
            continue
        fixtures = index.pair(observation.kickoff_at, home, away)
        if len(fixtures) == 1:
            landed[observation.provider_competition_id].append((observation, fixtures[0]))
    return [
        _competition_record(key, current.get(key), landed.get(key, [])) for key in sorted(wanted)
    ]


def _competition_record(
    provider_id: str,
    mapping: ProviderMapping | None,
    landed: list[tuple[Observation, VerifiedFixture]],
) -> dict[str, Any]:
    targets = Counter(fixture.competition_id for _, fixture in landed)
    target, support = targets.most_common(1)[0] if targets else (None, 0)
    agreeing = [item for item in landed if item[1].competition_id == target]
    score_conflicts = sum(score_agrees(obs, fixture) is False for obs, fixture in agreeing)
    pairs = {(obs.home, obs.away) for obs, _ in agreeing}
    summary = {
        "provider_entity_id": provider_id,
        "mapping_id": str(mapping.mapping_id) if mapping else None,
        "case_key": f"competition:{mapping.mapping_id}" if mapping else None,
        "current_canonical_id": str(mapping.canonical_id) if mapping else None,
        "current_trusted": bool(mapping and mapping.trusted),
        "target_canonical_id": str(target) if target else None,
        "supporting_matches": support,
        "distinct_team_pairs": len(pairs),
        "conflicting_matches": sum(targets.values()) - support,
        "score_conflicts": score_conflicts,
        "repoints": bool(mapping and target and target != mapping.canonical_id),
        "policy_version": POLICY_VERSION,
    }
    if mapping is None:
        decision = ("REVIEW", "NO_CURRENT_MAPPING")
    elif summary["conflicting_matches"]:
        decision = ("REJECT", "VERIFIED_FIXTURES_IN_DIFFERENT_COMPETITIONS")
    elif target is None:
        decision = ("REVIEW", "NO_ANCHORED_VERIFIED_FIXTURE_EVIDENCE")
    elif support < MIN_SUPPORT or len(pairs) < MIN_OPPONENTS or score_conflicts:
        decision = ("REVIEW", "INSUFFICIENT_REPEATED_EVIDENCE")
    elif summary["repoints"] and mapping.corroborated:
        decision = ("REVIEW", "EVIDENCE_CONTRADICTS_CORROBORATED_CURRENT_TARGET")
    else:
        decision = (
            "ADMIT",
            "REPOINT_TO_VERIFIED_COMPETITION" if summary["repoints"] else "CONFIRMS_CURRENT_TARGET",
        )
    return {"decision": decision[0], "reason": decision[1], **summary}


# -- Database loading (read-only) -------------------------------------------------------

_OBSERVATIONS = """
SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id, o.provider_competition_id,
       o.provider_home_team_id, o.provider_away_team_id, o.kickoff_at, o.canonical_status,
       o.home_score, o.away_score
FROM football.product_provider_fixture_observations o
WHERE o.provider_code = %s AND o.provider_home_team_id IS NOT NULL
  AND o.provider_away_team_id IS NOT NULL AND o.provider_competition_id IS NOT NULL
ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC
"""

_TEAM_MAPPINGS = """
SELECT m.provider_team_id, m.id, m.effective_team_id,
       m.valid_to IS NULL AND football.product_mapping_trusted('team', m.id, m.effective_team_id),
       m.valid_to IS NULL, m.mapping_method,
       EXISTS (SELECT 1 FROM football.team_provider_mappings o
               WHERE o.team_id = m.effective_team_id AND o.provider_id <> m.provider_id
                 AND o.valid_to IS NULL
                 AND football.product_mapping_trusted('team', o.id, o.team_id))
FROM football.product_effective_team_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %s AND (m.valid_to IS NULL OR m.id = ANY(%s))
"""

_COMPETITION_MAPPINGS = """
SELECT m.provider_competition_id, m.id, m.competition_id,
       football.product_mapping_trusted('competition', m.id, m.competition_id), TRUE,
       m.mapping_method,
       EXISTS (SELECT 1 FROM football.competition_provider_mappings o
               WHERE o.competition_id = m.competition_id AND o.provider_id <> m.provider_id
                 AND o.valid_to IS NULL
                 AND football.product_mapping_trusted('competition', o.id, o.competition_id))
FROM football.competition_provider_mappings m
JOIN football.providers p ON p.id = m.provider_id
-- V1 scores whole native IDs; scoped native IDs are scored by competition_discovery (V2).
WHERE p.code = %s AND m.valid_to IS NULL AND m.provider_competition_scope = ''
"""

_VERIFIED_FIXTURES = """
SELECT f.fixture_id, f.competition_id,
       football.product_fixture_team_at(f.fixture_id, f.home_team_id, %(knowledge_time)s),
       football.product_fixture_team_at(f.fixture_id, f.away_team_id, %(knowledge_time)s),
       f.kickoff_at, f.status, f.home_score, f.away_score
FROM football.product_fixtures f
WHERE f.identity_status = 'VERIFIED' AND f.kickoff_at = ANY(%(kickoffs)s)
ORDER BY f.kickoff_at, f.fixture_id
"""


def load_observations(connection: Connection[Any], provider: str) -> list[Observation]:
    return [Observation(*row) for row in connection.execute(_OBSERVATIONS, (provider,))]


def load_team_mappings(
    connection: Connection[Any], provider: str, include: Iterable[UUID] = ()
) -> dict[str, list[ProviderMapping]]:
    result: dict[str, list[ProviderMapping]] = defaultdict(list)
    for row in connection.execute(_TEAM_MAPPINGS, (provider, list(include))):
        result[row[0]].append(ProviderMapping(*row))
    return result


def load_competition_mappings(
    connection: Connection[Any], provider: str
) -> dict[str, ProviderMapping]:
    return {
        row[0]: ProviderMapping(*row)
        for row in connection.execute(_COMPETITION_MAPPINGS, (provider,))
    }


def load_fixture_index(
    connection: Connection[Any], observations: Iterable[Observation]
) -> FixtureIndex:
    return FixtureIndex(
        load_verified_fixtures(connection, (item.kickoff_at for item in observations))
    )


def load_verified_fixtures(
    connection: Connection[Any], kickoffs: Iterable[datetime]
) -> Iterator[VerifiedFixture]:
    """Read indexed exact-kickoff batches in the caller's single audit snapshot."""
    clock = connection.execute("SELECT statement_timestamp()").fetchone()
    assert clock is not None
    for batch in batched(sorted(set(kickoffs)), _FIXTURE_KICKOFF_BATCH_SIZE, strict=False):
        for row in connection.execute(
            _VERIFIED_FIXTURES, {"knowledge_time": clock[0], "kickoffs": list(batch)}
        ):
            yield VerifiedFixture(*row)


def by_team(observations: Iterable[Observation]) -> dict[str, list[Observation]]:
    result: dict[str, list[Observation]] = defaultdict(list)
    for item in observations:
        result[item.home].append(item)
        result[item.away].append(item)
    return result
