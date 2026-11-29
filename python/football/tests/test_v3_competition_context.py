"""V3 M09: fact-derived competition context, connectivity and shrinkage."""

from __future__ import annotations

import inspect
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from football.forecasting import competition_context as context
from football.forecasting.competition_context import ContextError, build_context
from football.forecasting.family_views import NO_HISTORY, OBSERVED, QualifiedFact, QualifiedFacts

A, B, C, D = (UUID(int=n) for n in (11, 12, 13, 14))
T = [UUID(int=100 + n) for n in range(6)]
CUTOFF = datetime(2030, 9, 1, tzinfo=UTC)


def _fact(
    n: int, competition: UUID | None, home: UUID, away: UUID, goals: tuple[int, int]
) -> QualifiedFact:
    kickoff = CUTOFF - timedelta(days=60 - n)
    return QualifiedFact(
        UUID(int=1000 + n),
        kickoff,
        kickoff + timedelta(hours=3),
        home,
        away,
        *goals,
        competition_id=competition,
    )


def _facts(*facts: QualifiedFact) -> QualifiedFacts:
    return QualifiedFacts(T[0], T[1], CUTOFF, CUTOFF, facts)


FACTS = _facts(
    _fact(1, A, T[0], T[1], (2, 1)),
    _fact(2, A, T[1], T[2], (1, 1)),
    _fact(3, B, T[2], T[3], (0, 0)),  # T2 plays in A and B: the bridge
    _fact(4, C, T[4], T[5], (3, 2)),  # C shares no team with A or B
)
PARENTS = {A: "England", B: "England", C: "Spain", D: "Spain"}


def test_connectivity_marks_what_is_identifiable() -> None:
    a = build_context(FACTS, A, PARENTS)
    assert (
        a.features["component_competitions"],
        a.features["bridge_teams"],
        a.features["identifiable"],
    ) == (2, 1, True)
    c = build_context(FACTS, C, PARENTS)
    assert (c.features["component_competitions"], c.features["identifiable"]) == (1, False)


def test_shrinkage_borrows_from_the_parent_exactly() -> None:
    a = build_context(FACTS, A, PARENTS, k=2.0)
    raw, parent = (3 + 2) / 2, (3 + 2 + 0) / 3
    assert a.features["raw_goal_rate"] == raw and a.features["parent_goal_rate"] == round(parent, 6)
    assert a.features["shrunk_goal_rate"] == round((2 * raw + 2.0 * parent) / 4, 6)
    assert a.missingness["shrunk_goal_rate"] == OBSERVED
    assert a.manifest["ablation_groups"]["shrinkage"][-1] == "shrunk_goal_rate"


def test_a_competition_without_history_is_explicitly_missing() -> None:
    d = build_context(FACTS, D, PARENTS)
    assert d.missingness["raw_goal_rate"] == NO_HISTORY and d.features["raw_goal_rate"] is None
    assert d.features["shrunk_goal_rate"] == d.features["parent_goal_rate"] == 5.0  # Spain: C only
    assert d.missingness["identifiable"] == NO_HISTORY


def test_context_needs_competitions_and_never_reads_candidates() -> None:
    with pytest.raises(ContextError, match="competition_id"):
        build_context(_facts(_fact(1, None, T[0], T[1], (1, 0))), A, PARENTS)
    imports = set(re.findall(r"^from (\S+) import", inspect.getsource(context), re.MULTILINE))
    assert not {m for m in imports if "candidate" in m or "disagreement" in m}
