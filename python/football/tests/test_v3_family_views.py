"""V3 M03: isolated family feature views over one shared point-in-time fact set."""

from __future__ import annotations

import inspect
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from football.forecasting import family_views as views
from football.forecasting.family_views import (
    NO_HISTORY,
    NOT_COLLECTED,
    OBSERVED,
    PARTIAL,
    FeatureViewError,
    QualifiedFact,
    QualifiedFacts,
    build_view,
    family_sources,
)

HOME, AWAY, OTHER = UUID(int=1), UUID(int=2), UUID(int=3)
CUTOFF = datetime(2030, 9, 1, tzinfo=UTC)


def _fact(
    n: int, home: UUID, away: UUID, goals: tuple[int, int], **stats: tuple[float, float]
) -> QualifiedFact:
    kickoff = CUTOFF - timedelta(days=30 - n)
    return QualifiedFact(
        UUID(int=100 + n),
        kickoff,
        kickoff + timedelta(hours=3),
        home,
        away,
        *goals,
        statistics=stats,
    )


def _facts(*facts: QualifiedFact) -> QualifiedFacts:
    return QualifiedFacts(HOME, AWAY, CUTOFF, CUTOFF + timedelta(hours=1), facts)


def test_each_family_reads_only_what_the_ownership_matrix_allows() -> None:
    facts = _facts(_fact(1, HOME, OTHER, (2, 0), corners=(6, 3), yellow_cards=(1, 2)))
    for family, sources in family_sources().items():
        view = build_view(family, facts)
        assert view.manifest["sources"] == list(sources)
        assert view.manifest["facts_sha256"] == facts.sha256
    with pytest.raises(FeatureViewError, match="unknown model family"):
        build_view("player_props", facts)


def test_fact_queries_never_touch_forecasts_predictions_or_registries() -> None:
    sql = (views.FACT_SQL + views.STATISTICS_SQL).lower()
    for table in ("forecast", "prediction", "model", "settlement", "champion", "report"):
        assert table not in sql
    # The view builder is a pure function of the fact set: no connection, no I/O.
    assert list(inspect.signature(build_view).parameters) == ["family", "facts"]
    imports = set(re.findall(r"^from (\S+) import", inspect.getsource(views), re.MULTILINE))
    assert imports <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "datetime",
        "pathlib",
        "typing",
        "uuid",
        "football.contracts.source",
        "football.forecasting.elo",
    }


def test_families_stay_independent_in_both_directions() -> None:
    base = _facts(
        _fact(1, HOME, OTHER, (2, 0), corners=(6, 3), yellow_cards=(1, 2)),
        _fact(2, OTHER, AWAY, (1, 1), corners=(4, 5), yellow_cards=(3, 0)),
    )
    changed_stats = _facts(
        *(replace(f, statistics={"corners": (9, 9), "yellow_cards": (5, 5)}) for f in base.facts)
    )
    changed_goals = _facts(*(replace(f, home_goals=f.home_goals + 3) for f in base.facts))

    def sha(family: str, facts: QualifiedFacts) -> object:
        return build_view(family, facts).manifest["view_sha256"]

    for family in ("match_outcome", "goals", "team_elo"):
        assert sha(family, base) == sha(family, changed_stats)
        assert sha(family, base) != sha(family, changed_goals)
    for family in ("corners", "cards"):
        assert sha(family, base) != sha(family, changed_stats)
        assert sha(family, base) == sha(family, changed_goals)
    # Outcome and goals share inputs but neither view contains the other's output.
    assert build_view("match_outcome", base).features == build_view("goals", base).features


def test_missingness_is_explicit() -> None:
    assert build_view("corners", _facts()).missingness["home_corners_for_avg"] == NO_HISTORY
    assert build_view("goals", _facts()).missingness["home_goals_for_avg"] == NO_HISTORY
    bare = _facts(_fact(1, HOME, OTHER, (1, 0)))
    assert build_view("corners", bare).missingness["home_corners_for_avg"] == NOT_COLLECTED
    assert build_view("corners", bare).features["home_corners_for_avg"] is None
    some = _facts(_fact(1, HOME, OTHER, (1, 0), corners=(7, 2)), _fact(2, AWAY, HOME, (0, 0)))
    view = build_view("corners", some)
    assert (view.missingness["home_corners_for_avg"], view.features["home_corners_for_avg"]) == (
        PARTIAL,
        7,
    )
    assert build_view("goals", some).missingness["home_goals_for_avg"] == OBSERVED


def test_a_fact_after_either_cutoff_is_refused() -> None:
    late = _fact(1, HOME, OTHER, (1, 0))
    with pytest.raises(FeatureViewError, match="not known before"):
        QualifiedFacts(HOME, AWAY, late.kickoff_at, late.known_at, (late,))
    with pytest.raises(FeatureViewError, match="not known before"):
        QualifiedFacts(
            HOME,
            AWAY,
            late.known_at - timedelta(seconds=1),
            late.known_at - timedelta(seconds=1),
            (late,),
        )


def test_history_the_rating_cannot_order_is_withheld_not_guessed() -> None:
    clash = _fact(1, HOME, OTHER, (1, 0))
    twin = replace(_fact(1, AWAY, HOME, (0, 0)), fixture_id=UUID(int=999))
    view = build_view("goals", _facts(clash, twin))
    assert (view.features["home_elo"], view.missingness["home_elo"]) == (
        None,
        views.CONFLICTING_HISTORY,
    )
    assert view.missingness["home_goals_for_avg"] == OBSERVED
