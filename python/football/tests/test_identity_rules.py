"""Shared identity rules: names, team categories, countries and same-identity-v1."""

from __future__ import annotations

import json
from uuid import UUID

import pytest
from football.identity.audit import QUERIES, exported_sql, read_exported, report
from football.identity.countries import club_country_keys, country_keys
from football.identity.decisions import Basis, Outcome
from football.identity.evidence import IdentityGraph, Target, build_graph, same_team
from football.identity.names import (
    fold,
    normalize_team_name,
    same_team_category,
    similar_names,
    team_category,
)

ITALY = country_keys("Italy")
LAZIO_FDUK, LAZIO_APIF, SS_LAZIO, LAZIO_ROMA = (UUID(int=n) for n in range(1, 5))
ROMA, AS_ROMA, LAZIO_W, LAZIO_U20, LAZIO_SPAIN = (UUID(int=n) for n in range(5, 10))
NAMES = {
    LAZIO_FDUK: "Lazio",
    LAZIO_APIF: "Lazio",
    SS_LAZIO: "SS Lazio",
    LAZIO_ROMA: "Lazio Roma",
    ROMA: "Roma",
    AS_ROMA: "AS Roma",
    LAZIO_W: "Lazio W",
    LAZIO_U20: "Lazio U20",
    LAZIO_SPAIN: "Lazio Madrid",
}
DECISION = UUID(int=99)
FIXTURE = UUID(int=100)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Sønderjyske", "Sonderjyske"),
        ("Bayern München", "Bayern Muenchen"),
        ("Atlético Madrid", "ATLETICO MADRID"),
        ("Inter", "Internazionale"),
        ("Paris Saint-Germain", "PSG"),
    ],
)
def test_one_fold_and_normalizer_for_accents_case_and_known_aliases(left: str, right: str) -> None:
    assert similar_names({normalize_team_name(left)}, {normalize_team_name(right)})


def test_fold_keeps_other_scripts() -> None:
    assert fold("Динамо") == "динамо"


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("Lazio", frozenset()),
        ("Lazio W", {"women"}),
        ("Lazio (W)", {"women"}),
        ("Ajax Vrouwen", {"women"}),
        ("Tigres Femenil", {"women"}),
        ("Benfica Fem", {"women"}),
        ("Lazio U20", {"youth"}),
        ("Lazio U-21", {"youth"}),
        ("Sevilla B", {"reserve"}),
        ("Celtic Res", {"reserve"}),
        ("Jong Ajax", {"reserve"}),
        ("Aurora F.C.", frozenset()),
        ("Aurora F. C.", frozenset()),
        ("D.C. United", frozenset()),
        ("C.S. Cartaginés", frozenset()),
        ("A.C.D. Nardo", frozenset()),
        ("C.R.D. Libolo", frozenset()),
        ("Independiente F.b.c.", frozenset()),
        ("Puertollano C.F.", frozenset()),
        ("Xerez D.F.C.", frozenset()),
        ("Esteghlal F.C.", frozenset()),
        ("K. Lierse S.K.", frozenset()),
        ("U.N.A.M. - Pumas", frozenset()),
        ("Shijiazhuang Y. J.", frozenset()),
        ("F.C. Barcelona B", {"reserve"}),
        ("Real Madrid C.F. C", {"reserve"}),
        ("Team B.", {"reserve"}),
        ("Team C.", {"reserve"}),
        ("Chelsea F.C. W", {"women"}),
        ("Arsenal W.F.C.", {"women"}),
        ("K. Beerschot V.A. Reserve U21", {"reserve", "youth"}),
    ],
)
def test_one_reading_of_womens_youth_and_reserve_sides(name: str, category: set[str]) -> None:
    assert team_category(name) == category


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Aurora F.C.", "aurora"),
        ("Aurora F. C.", "aurora"),
        ("Aurora FC", "aurora"),
        ("Aurora F C", "aurora"),
        ("F. C. Tokyo", "tokyo"),
        ("S.C. Internacional", "internacional"),
        ("A.F.C. Bournemouth", "bournemouth"),
        ("Esteghlal F.C.", "esteghlal"),
        ("Puertollano C.F.", "puertollano"),
        ("E.C. Bahia", "ec bahia"),
        ("R.C. Lens", "rc lens"),
        ("A.C. Milan", "ac milan"),
        ("C.S. Cartaginés", "cs cartagines"),
        ("D.C. United", "dc united"),
        ("K. Lierse S.K.", "k lierse sk"),
        ("K. Lierse SK", "k lierse sk"),
        ("Xerez D.F.C.", "xerez dfc"),
        ("Independiente F.b.c.", "independiente fbc"),
        ("U.N.A.M. - Pumas", "unam pumas"),
        ("F.C. Barcelona B", "barcelona b"),
        ("Chelsea F.C. W", "chelsea w"),
    ],
)
def test_normalize_team_name_collapses_and_strips_dotted_club_abbreviations(
    raw: str, expected: str
) -> None:
    assert normalize_team_name(raw) == expected


def test_different_kinds_of_side_are_never_one_team() -> None:
    assert same_team_category("SS Lazio", "Lazio")
    assert not same_team_category("Lazio", "Lazio W")
    assert not same_team_category("Lazio W", "Lazio U20")
    assert not same_team_category("Sevilla", "Sevilla B")


def test_country_keys() -> None:
    assert country_keys("Türkiye".replace("ü", "u")) == country_keys("Turkey")
    assert country_keys("England") & country_keys("United Kingdom")
    assert not country_keys("World")
    assert club_country_keys("Canada") & country_keys("USA")


def _graph(
    settled: list[tuple[UUID, UUID, int, bool]],
    merges: tuple[tuple[UUID, UUID, str], ...] = (),
) -> IdentityGraph:
    return build_graph(
        [(a, s, d, DECISION) for a, s, d in merges],
        [(a, b, n, FIXTURE, met) for a, b, n, met in settled],
        NAMES,
    )


def _target(anchor: UUID, *, met: bool = False, names: frozenset[str] = frozenset()) -> Target:
    return Target(str(anchor), frozenset({anchor}), ITALY, names, met)


def test_roma_lazio_regression_settled_duplicates_join_every_lazio_identity() -> None:
    graph = _graph([(LAZIO_APIF, SS_LAZIO, 225, False), (LAZIO_FDUK, LAZIO_APIF, 98, False)])
    for team in (LAZIO_APIF, LAZIO_FDUK):
        anchor = SS_LAZIO if team == LAZIO_APIF else LAZIO_APIF
        decision = same_team(graph, team, _target(anchor), ITALY)
        assert decision.outcome is Outcome.RESOLVED
        assert decision.basis is Basis.RESOLVED_FIXTURES
        assert decision.evidence["rule"] == "same-identity-v1"


def test_teams_that_played_each_other_are_never_one_team() -> None:
    # Roma and Lazio share a city, a country and settled duplicates of their derby.
    graph = _graph([(ROMA, LAZIO_APIF, 4, True)])
    decision = same_team(graph, ROMA, _target(LAZIO_APIF, met=True), ITALY)
    assert (decision.outcome, decision.reason) == (Outcome.AMBIGUOUS, "PLAYED_EACH_OTHER")


def test_a_merge_outranks_fixtures_and_a_reversed_merge_withdraws_both() -> None:
    merged = _graph([], ((LAZIO_ROMA, SS_LAZIO, "MERGED"),))
    decision = same_team(merged, LAZIO_ROMA, _target(SS_LAZIO), ITALY)
    assert (decision.basis, decision.evidence["merge_decision_id"]) == (
        Basis.TEAM_MERGE,
        str(DECISION),
    )
    reversed_ = _graph([(LAZIO_ROMA, SS_LAZIO, 9, False)], ((LAZIO_ROMA, SS_LAZIO, "REVERSED"),))
    assert same_team(reversed_, LAZIO_ROMA, _target(SS_LAZIO), ITALY).outcome is Outcome.NO_MATCH


@pytest.mark.parametrize(
    ("team", "count", "team_countries", "reason"),
    [
        (LAZIO_W, 5, ITALY, "SQUAD_SIDE"),
        (LAZIO_U20, 5, ITALY, "SQUAD_SIDE"),
        (LAZIO_SPAIN, 5, country_keys("Spain"), "COUNTRY_DIFFERS"),
        (AS_ROMA, 1, ITALY, "ONE_MATCH_AND_NAME_DIFFERS"),
    ],
)
def test_fixture_evidence_is_held_when_a_safety_rule_applies(
    team: UUID, count: int, team_countries: frozenset[str], reason: str
) -> None:
    graph = _graph([(team, SS_LAZIO, count, False)])
    decision = same_team(graph, team, _target(SS_LAZIO), team_countries)
    assert (decision.outcome, decision.reason) == (Outcome.AMBIGUOUS, reason)


def test_one_settled_match_links_only_when_the_names_agree() -> None:
    graph = _graph([(LAZIO_APIF, SS_LAZIO, 1, False)])
    assert same_team(graph, LAZIO_APIF, _target(SS_LAZIO), ITALY).outcome is Outcome.RESOLVED


def test_unknown_country_never_contradicts() -> None:
    graph = _graph([(LAZIO_APIF, SS_LAZIO, 3, False)])
    assert same_team(graph, LAZIO_APIF, _target(SS_LAZIO), frozenset()).resolved


def _rows(settled: list[tuple[UUID, UUID, int, bool]]) -> dict[str, list[tuple[object, ...]]]:
    return {
        "totals": [tuple(range(10))],
        "merges": [],
        "settled": [(a, b, n, FIXTURE, met) for a, b, n, met in settled],
        "teams": list(NAMES.items()),
        "countries": [(team, "Italy") for team in NAMES],
        "competition_pairs": [],
        "competition_names": [],
    }


def test_audit_groups_resolvable_identities_and_flags_groups_joining_rivals() -> None:
    clean = report(
        _rows([(LAZIO_APIF, SS_LAZIO, 225, False), (LAZIO_FDUK, LAZIO_APIF, 98, False)]),
        [f"c{n}" for n in range(10)],
    )["team_duplicates"]
    assert (clean["groups_resolvable"], clean["redundant_identities"]) == (1, 2)
    assert clean["groups_conflicting"] == 0
    # A chain through a wrongly settled derby joins Roma to Lazio: held, never merged.
    tangled = report(
        _rows(
            [
                (LAZIO_APIF, SS_LAZIO, 225, False),
                (ROMA, SS_LAZIO, 2, False),
                (ROMA, LAZIO_APIF, 1, True),
            ]
        ),
        [f"c{n}" for n in range(10)],
    )
    assert tangled["team_duplicates"]["groups_conflicting"] == 1
    assert tangled["team_duplicates"]["pairs_held"] == {"PLAYED_EACH_OTHER": 1}


def test_audit_reads_operating_sql_exports_with_any_text_and_refuses_truncation() -> None:
    texts = {name: "rows\n[]" for name in QUERIES}
    texts["totals"] = "rows\n" + json.dumps([{f"c{n}": 1 for n in range(10)}])
    texts["teams"] = "rows\n" + json.dumps([{"team_id": str(LAZIO_APIF), "name": "Lazio\tRoma"}])
    texts["settled"] = "rows\n" + json.dumps(
        [{"a": str(LAZIO_APIF), "b": str(SS_LAZIO), "n": 3, "f": str(FIXTURE), "met": False}]
    )
    rows, columns = read_exported(texts)
    assert rows["settled"] == [(LAZIO_APIF, SS_LAZIO, 3, FIXTURE, False)]
    assert rows["teams"] == [(LAZIO_APIF, "Lazio\tRoma")]
    assert columns[0] == "c0"
    texts["teams"] = "rows\n... stopped after 1 rows (OPERATING_SQL_ROWS)"
    with pytest.raises(ValueError, match="incomplete"):
        read_exported(texts)
    assert exported_sql("SELECT 1 AS x").startswith("SELECT coalesce(json_agg(q)")


def test_team_category_preserves_prefix_initials_and_detects_trailing_reserves() -> None:
    from football.identity.names import team_category

    assert team_category("B. Bystrica W") == frozenset({"women"})
    assert team_category("B 93 W") == frozenset({"women"})
    assert team_category("Hearts B") == frozenset({"reserve"})
    assert team_category("Velez Sarsfield 2") == frozenset({"reserve"})
    assert team_category("Floridsdorfer AC (Am)") == frozenset({"reserve"})
    assert team_category("1 de Mayo") == frozenset()
