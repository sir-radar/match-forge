"""Shared qualified facts and isolated per-family feature views (V3 M03).

One point-in-time fact set is read per fixture: finished matches of either team
that the eligible-history function qualifies at the knowledge cutoff, kicked off
before the football cutoff, plus their full-match statistics observed by the
knowledge cutoff. Each specialist family's feature view is a pure function of that
fact set and of the sources ``config/v3-ownership-matrix.json`` lets it read. No
view reads a forecast, a prediction or another family's view, so outcome and goals
candidates (and corners and cards) stay independent in both directions.

Every feature carries an explicit missingness state, and every view a manifest that
binds the family, the cutoffs, the exact fact set and the view itself by SHA-256.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from football.contracts.source import canonical_json_bytes
from football.forecasting.elo import EloConfig, EloContractError, EloMatch, TeamEloModel

CONTRACT = "family-feature-views-v1"
FORM_WINDOW = 10
_MATRIX_PATH = "config/v3-ownership-matrix.json"
_STATISTICS = {"corners": ("corners",), "cards": ("yellow_cards", "red_cards")}

# Missingness states: a value, no qualified match at all, matches without the
# statistic, or some matches with it.
OBSERVED, NO_HISTORY, NOT_COLLECTED, PARTIAL = "OBSERVED", "NO_HISTORY", "NOT_COLLECTED", "PARTIAL"
# Qualified history the rating contract cannot order (e.g. one team in two matches
# at the same timestamp): the rating is withheld, never guessed.
CONFLICTING_HISTORY = "CONFLICTING_HISTORY"


class FeatureViewError(ValueError):
    """A fact set or view request breaks the feature-view contract."""


def family_sources() -> dict[str, tuple[str, ...]]:
    """The sources each family may read, from the ownership matrix (the single owner)."""
    matrix = next(
        parent / _MATRIX_PATH
        for parent in Path(__file__).resolve().parents
        if (parent / _MATRIX_PATH).is_file()
    )
    families = json.loads(matrix.read_text())["model_boundaries"]["families"]
    return {name: tuple(spec["may_read"]) for name, spec in sorted(families.items())}


@dataclass(frozen=True, slots=True)
class QualifiedFact:
    fixture_id: UUID
    kickoff_at: datetime
    known_at: datetime
    home_team_id: UUID
    away_team_id: UUID
    home_goals: int
    away_goals: int
    # metric -> (home, away); a metric absent here was not collected for this match.
    statistics: Mapping[str, tuple[float | None, float | None]] = field(default_factory=dict)
    # The match's competition (M09 context); None when the caller did not load it.
    competition_id: UUID | None = None

    def record(self) -> dict[str, Any]:
        record = {
            "fixture_id": str(self.fixture_id),
            "kickoff_at": self.kickoff_at.isoformat(),
            "known_at": self.known_at.isoformat(),
            "home_team_id": str(self.home_team_id),
            "away_team_id": str(self.away_team_id),
            "home_goals": self.home_goals,
            "away_goals": self.away_goals,
            "statistics": {key: list(value) for key, value in sorted(self.statistics.items())},
        }
        if self.competition_id is not None:
            record["competition_id"] = str(self.competition_id)
        return record


@dataclass(frozen=True, slots=True)
class QualifiedFacts:
    home_team_id: UUID
    away_team_id: UUID
    football_cutoff: datetime
    knowledge_cutoff: datetime
    facts: tuple[QualifiedFact, ...]

    def __post_init__(self) -> None:
        for value in (self.football_cutoff, self.knowledge_cutoff):
            if value.tzinfo is None:
                raise FeatureViewError("cutoffs must include a timezone")
        if self.football_cutoff > self.knowledge_cutoff:
            raise FeatureViewError("the football cutoff must not follow the knowledge cutoff")
        for fact in self.facts:
            if fact.kickoff_at >= self.football_cutoff or fact.known_at > self.knowledge_cutoff:
                raise FeatureViewError(f"fact {fact.fixture_id} is not known before the cutoffs")

    @property
    def sha256(self) -> str:
        records = sorted((fact.record() for fact in self.facts), key=lambda r: r["fixture_id"])
        return hashlib.sha256(canonical_json_bytes(records)).hexdigest()


@dataclass(frozen=True, slots=True)
class FamilyFeatureView:
    family: str
    features: Mapping[str, float | int | None]
    missingness: Mapping[str, str]
    manifest: Mapping[str, Any]


def _team_rows(facts: Sequence[QualifiedFact], team: UUID) -> list[tuple[QualifiedFact, bool]]:
    rows = [
        (fact, fact.home_team_id == team)
        for fact in facts
        if team in (fact.home_team_id, fact.away_team_id)
    ]
    return sorted(rows, key=lambda row: (row[0].kickoff_at, str(row[0].fixture_id)))[-FORM_WINDOW:]


def _goal_form(
    facts: Sequence[QualifiedFact], side: str, team: UUID, out: dict[str, Any], miss: dict[str, str]
) -> None:
    rows = _team_rows(facts, team)
    out[f"{side}_matches"] = len(rows)
    for name, pick in (("goals_for", True), ("goals_against", False)):
        key = f"{side}_{name}_avg"
        if not rows:
            out[key], miss[key] = None, NO_HISTORY
            continue
        values = [
            (fact.home_goals if is_home == pick else fact.away_goals) for fact, is_home in rows
        ]
        out[key], miss[key] = round(sum(values) / len(values), 6), OBSERVED


def _statistic_form(
    facts: Sequence[QualifiedFact],
    side: str,
    team: UUID,
    metric: str,
    out: dict[str, Any],
    miss: dict[str, str],
) -> None:
    rows = _team_rows(facts, team)
    for name, own in (("for", True), ("against", False)):
        key = f"{side}_{metric}_{name}_avg"
        values = []
        for fact, is_home in rows:
            pair = fact.statistics.get(metric)
            value = None if pair is None else pair[0 if is_home == own else 1]
            if value is not None:
                values.append(value)
        out[f"{key}_matches"] = len(values)
        if not rows:
            out[key], miss[key] = None, NO_HISTORY
        elif not values:
            out[key], miss[key] = None, NOT_COLLECTED
        else:
            out[key] = round(sum(values) / len(values), 6)
            miss[key] = OBSERVED if len(values) == len(rows) else PARTIAL


def _elo(facts: QualifiedFacts, out: dict[str, Any], miss: dict[str, str]) -> None:
    model = TeamEloModel(EloConfig(model_version="family-views-elo-v1"))
    try:
        run = model.rate(
            tuple(
                EloMatch(
                    match_id=fact.fixture_id,
                    competition_id=fact.fixture_id,
                    kickoff_at=fact.kickoff_at,
                    home_team_id=fact.home_team_id,
                    away_team_id=fact.away_team_id,
                    home_score=fact.home_goals,
                    away_score=fact.away_goals,
                )
                for fact in facts.facts
            )
        )
    except EloContractError:
        for side in ("home", "away"):
            out[f"{side}_elo"], miss[f"{side}_elo"] = None, CONFLICTING_HISTORY
        return
    for side, team in (("home", facts.home_team_id), ("away", facts.away_team_id)):
        rated = any(team in (f.home_team_id, f.away_team_id) for f in facts.facts)
        out[f"{side}_elo"] = round(model.rating_before(run, team, facts.football_cutoff), 6)
        miss[f"{side}_elo"] = OBSERVED if rated else NO_HISTORY


def build_view(family: str, facts: QualifiedFacts) -> FamilyFeatureView:
    """The family's isolated feature view; a pure function of the shared fact set."""
    sources = family_sources()
    if family not in sources:
        raise FeatureViewError(f"unknown model family: {family}")
    allowed = sources[family]
    out: dict[str, Any] = {}
    miss: dict[str, str] = {}
    teams = (("home", facts.home_team_id), ("away", facts.away_team_id))
    if family == "team_elo" or "team_elo" in allowed:
        _elo(facts, out, miss)
    if family in ("match_outcome", "goals"):
        for side, team in teams:
            _goal_form(facts.facts, side, team, out, miss)
    for metric in _STATISTICS.get(family, ()):
        for side, team in teams:
            _statistic_form(facts.facts, side, team, metric, out, miss)
    body = {"family": family, "features": out, "missingness": miss}
    manifest = {
        "contract": CONTRACT,
        "family": family,
        "sources": list(allowed),
        "home_team_id": str(facts.home_team_id),
        "away_team_id": str(facts.away_team_id),
        "football_cutoff": facts.football_cutoff.isoformat(),
        "knowledge_cutoff": facts.knowledge_cutoff.isoformat(),
        "fact_count": len(facts.facts),
        "facts_sha256": facts.sha256,
        "view_sha256": hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
    }
    return FamilyFeatureView(family, out, miss, manifest)


# Fact tables only: no forecast, prediction, registry or settlement table is read.
FACT_SQL = """
SELECT fixture_id, kickoff_at, known_at, home_team_id, away_team_id, home_goals, away_goals,
       competition_id
FROM football.product_eligible_history_at(%(knowledge)s)
WHERE ((source_kickoff_precision = 'EXACT' AND kickoff_at < %(football)s)
       OR (source_kickoff_precision = 'DATE_ONLY' AND kickoff_at::date < %(football)s::date))
  AND (home_team_id IN (%(home)s, %(away)s) OR away_team_id IN (%(home)s, %(away)s))
  AND known_at <= %(knowledge)s
  AND football.history_regulation_score(fixture_id, competition_id, %(knowledge)s)
ORDER BY kickoff_at, fixture_id
"""

STATISTICS_SQL = """
SELECT DISTINCT ON (canonical_fixture_id) canonical_fixture_id, payload
FROM football.product_provider_resource_observations
WHERE resource_type = 'NORMALIZED_STATISTICS' AND point_in_time_eligibility = 'ELIGIBLE'
  AND canonical_fixture_id = ANY(%(fixtures)s::uuid[]) AND known_at <= %(knowledge)s
ORDER BY canonical_fixture_id, known_at DESC, semantic_sha256
"""


def _full_match_statistics(
    payload: Mapping[str, Any],
) -> dict[str, tuple[float | None, float | None]]:
    wanted = {metric for metrics in _STATISTICS.values() for metric in metrics}
    result: dict[str, tuple[float | None, float | None]] = {}
    for row in payload.get("statistics") or []:
        if row.get("period") == "FULL_MATCH" and row.get("metric") in wanted:
            result[row["metric"]] = (row.get("home"), row.get("away"))
    return result


def load_qualified_facts(
    connection: Any,
    home_team_id: UUID,
    away_team_id: UUID,
    football_cutoff: datetime,
    knowledge_cutoff: datetime,
) -> QualifiedFacts:
    """The shared point-in-time fact set for a home/away pairing at the given cutoffs."""
    parameters = {
        "home": home_team_id,
        "away": away_team_id,
        "football": football_cutoff,
        "knowledge": knowledge_cutoff,
    }
    rows = connection.execute(FACT_SQL, parameters).fetchall()
    statistics = {
        fixture: _full_match_statistics(payload)
        for fixture, payload in connection.execute(
            STATISTICS_SQL,
            {"fixtures": [str(row[0]) for row in rows], "knowledge": knowledge_cutoff},
        ).fetchall()
    }
    facts = tuple(
        QualifiedFact(
            fixture_id=fixture,
            kickoff_at=kickoff,
            known_at=known,
            home_team_id=home,
            away_team_id=away,
            home_goals=home_goals,
            away_goals=away_goals,
            statistics=statistics.get(fixture, {}),
            competition_id=competition,
        )
        for fixture, kickoff, known, home, away, home_goals, away_goals, competition in rows
    )
    return QualifiedFacts(home_team_id, away_team_id, football_cutoff, knowledge_cutoff, facts)


BULK_FACT_SQL = """
WITH requests AS (
    SELECT * FROM unnest(%(index)s::int[], %(home)s::uuid[], %(away)s::uuid[],
                         %(football)s::timestamptz[]) AS r(index, home, away, football)
), history AS MATERIALIZED (
    SELECT * FROM football.product_eligible_history_at(%(knowledge)s)
    WHERE known_at <= %(knowledge)s
      AND (home_team_id = ANY(%(teams)s::uuid[]) OR away_team_id = ANY(%(teams)s::uuid[]))
      AND football.history_regulation_score(fixture_id, competition_id, %(knowledge)s)
)
SELECT r.index, h.fixture_id, h.kickoff_at, h.known_at, h.home_team_id, h.away_team_id,
       h.home_goals, h.away_goals, h.competition_id
FROM requests r JOIN history h
  ON (h.home_team_id IN (r.home, r.away) OR h.away_team_id IN (r.home, r.away))
 AND ((h.source_kickoff_precision = 'EXACT' AND h.kickoff_at < r.football)
      OR (h.source_kickoff_precision = 'DATE_ONLY' AND h.kickoff_at::date < r.football::date))
ORDER BY r.index, h.kickoff_at, h.fixture_id
"""


def load_qualified_facts_many(
    connection: Any,
    requests: Sequence[tuple[UUID, UUID, datetime, datetime]],
) -> list[QualifiedFacts]:
    """The same fact sets as load_qualified_facts for many (home, away, football cutoff,
    knowledge cutoff) requests, in request order.

    Eligibility is evaluated once per distinct knowledge cutoff, never once for all: a
    later evaluation could reflect corrections that were not yet known at an earlier
    cutoff, which would leak them into earlier fixtures' features.
    """
    groups: dict[datetime, list[int]] = {}
    for index, (_, _, _, knowledge) in enumerate(requests):
        groups.setdefault(knowledge, []).append(index)
    rows_by_request: dict[int, list[tuple[Any, ...]]] = {i: [] for i in range(len(requests))}
    for knowledge, indexes in groups.items():
        teams = sorted({str(t) for i in indexes for t in requests[i][:2]})
        rows = connection.execute(
            BULK_FACT_SQL,
            {
                "index": indexes,
                "home": [str(requests[i][0]) for i in indexes],
                "away": [str(requests[i][1]) for i in indexes],
                "football": [requests[i][2] for i in indexes],
                "knowledge": knowledge,
                "teams": teams,
            },
        ).fetchall()
        fixtures = sorted({str(row[1]) for row in rows})
        statistics = {
            fixture: _full_match_statistics(payload)
            for fixture, payload in connection.execute(
                STATISTICS_SQL, {"fixtures": fixtures, "knowledge": knowledge}
            ).fetchall()
        }
        for index, *fact in rows:
            fixture, kickoff, known, home, away, home_goals, away_goals, competition = fact
            rows_by_request[index].append(
                (
                    fixture,
                    kickoff,
                    known,
                    home,
                    away,
                    home_goals,
                    away_goals,
                    competition,
                    statistics.get(fixture, {}),
                )
            )
    result = []
    for index, (home_team, away_team, football, knowledge) in enumerate(requests):
        facts = []
        for row in rows_by_request[index]:
            fixture, kickoff, known, home, away, home_goals, away_goals, competition, stats = row
            facts.append(
                QualifiedFact(
                    fixture_id=fixture,
                    kickoff_at=kickoff,
                    known_at=known,
                    home_team_id=home,
                    away_team_id=away,
                    home_goals=home_goals,
                    away_goals=away_goals,
                    statistics=stats,
                    competition_id=competition,
                )
            )
        result.append(QualifiedFacts(home_team, away_team, football, knowledge, tuple(facts)))
    return result
