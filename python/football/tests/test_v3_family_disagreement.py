"""V3 M06: a read-only, like-for-like disagreement check between outcome and goals."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import numpy as np
import pytest
from football.forecasting import goals_candidate, outcome_candidate
from football.forecasting.family_disagreement import DisagreementError, compare
from football.forecasting.family_views import QualifiedFact, QualifiedFacts, build_view

HOME, AWAY, OTHER = UUID(int=1), UUID(int=2), UUID(int=3)
CUTOFF = datetime(2030, 9, 1, tzinfo=UTC)


def _facts(knowledge: datetime = CUTOFF + timedelta(hours=1)) -> QualifiedFacts:
    rows = []
    for n, (home, away, goals) in enumerate(
        [(HOME, OTHER, (2, 0)), (OTHER, AWAY, (1, 1)), (HOME, AWAY, (3, 1)), (AWAY, OTHER, (0, 2))]
    ):
        kickoff = CUTOFF - timedelta(days=30 - n)
        rows.append(
            QualifiedFact(
                UUID(int=100 + n), kickoff, kickoff + timedelta(hours=3), home, away, *goals
            )
        )
    return QualifiedFacts(HOME, AWAY, CUTOFF, knowledge, tuple(rows))


def _models() -> tuple[outcome_candidate.OutcomeCandidate, goals_candidate.GoalsCandidate]:
    rng = np.random.default_rng(4)
    facts = _facts()
    outcome_views, labels, goal_views, scores = [], [], [], []
    for _ in range(300):
        o, g = build_view("match_outcome", facts), build_view("goals", facts)
        outcome_views.append(o)
        goal_views.append(g)
        labels.append(rng.choice(outcome_candidate.OUTCOMES))
        scores.append((int(rng.poisson(1.4)), int(rng.poisson(1.1))))
    return outcome_candidate.fit(outcome_views, labels), goals_candidate.fit(goal_views, scores)


def test_paired_predictions_are_compared_and_left_unchanged() -> None:
    outcome_model, goals_model = _models()
    facts = _facts()
    o_view, g_view = build_view("match_outcome", facts), build_view("goals", facts)
    o_pred, g_pred = outcome_model.predict(o_view), goals_model.predict(g_view)
    before = (o_pred.probabilities, g_pred.payload)
    report = compare(o_view, o_pred, g_view, g_pred)
    assert (o_pred.probabilities, g_pred.payload) == before  # no silent correction
    assert report.outcome == outcome_model.predict(o_view).probabilities
    assert report.goals_implied == goals_candidate.result_marginals(g_pred.payload)
    a = (report.outcome.home, report.outcome.draw, report.outcome.away)
    b = (report.goals_implied.home, report.goals_implied.draw, report.goals_implied.away)
    assert math.isclose(
        report.total_variation, 0.5 * sum(abs(x - y) for x, y in zip(a, b, strict=True))
    )
    assert 0 <= report.jensen_shannon <= math.log(2)
    assert report.manifest["facts_sha256"] == facts.sha256


def test_identical_distributions_do_not_disagree() -> None:
    outcome_model, goals_model = _models()
    facts = _facts()
    o_view, g_view = build_view("match_outcome", facts), build_view("goals", facts)
    g_pred = goals_model.predict(g_view)
    same = replace(
        outcome_model.predict(o_view),
        probabilities=goals_candidate.result_marginals(g_pred.payload),
    )
    report = compare(o_view, same, g_view, g_pred)
    assert report.total_variation == pytest.approx(0, abs=1e-12)
    assert report.jensen_shannon == pytest.approx(0, abs=1e-12)


def test_only_like_for_like_pairs_are_compared() -> None:
    outcome_model, goals_model = _models()
    o_view = build_view("match_outcome", _facts())
    later = build_view("goals", _facts(CUTOFF + timedelta(days=2)))
    with pytest.raises(DisagreementError, match="same horizon and basis"):
        compare(o_view, outcome_model.predict(o_view), later, goals_model.predict(later))
    g_view = build_view("goals", _facts())
    base = _facts()
    other = build_view("goals", replace(base, facts=base.facts[:2]))  # different content
    with pytest.raises(DisagreementError, match="not made from this view"):
        compare(o_view, outcome_model.predict(o_view), g_view, goals_model.predict(other))
    with pytest.raises(DisagreementError, match="match_outcome view with a goals view"):
        compare(g_view, outcome_model.predict(o_view), o_view, goals_model.predict(g_view))
