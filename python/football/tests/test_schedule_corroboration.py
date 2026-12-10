from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from football.product.domain import normalize_team_name
from football.product.schedule_corroboration import (
    Canonical,
    Observed,
    align,
    category,
    rescheduled,
)

NAMESPACE = UUID("00000000-0000-0000-0000-000000000492")
LEAGUE = uuid5(NAMESPACE, "league")
CLUBS = ("Alpha Town", "Bravo City", "Charlie United", "Delta Rovers")
START = datetime(2026, 9, 5, 15, tzinfo=UTC)


def team(name: str) -> UUID:
    return uuid5(NAMESPACE, name)


def season(
    names: dict[str, str] | None = None, competition: UUID = LEAGUE
) -> tuple[list[Observed], list[Canonical], dict[UUID, str]]:
    names = names or {}
    pairs = [(h, a) for h in CLUBS for a in CLUBS if h != a]
    observed, canonical = [], []
    for index, (home, away) in enumerate(pairs):
        kickoff = START + timedelta(days=7 * index)
        observed.append(
            Observed(
                f"m{index}",
                f"p{home[0]}",
                names.get(home, home),
                f"p{away[0]}",
                names.get(away, away),
                kickoff,
            )
        )
        canonical.append(
            Canonical(
                uuid5(NAMESPACE, f"{competition}{index}"),
                competition,
                team(home),
                frozenset({normalize_team_name(home)}),
                team(away),
                frozenset({normalize_team_name(away)}),
                kickoff + timedelta(minutes=5),
            )
        )
    return observed, canonical, {team(name): name for name in CLUBS}


def test_schedule_proves_a_team_whose_name_differs() -> None:
    observed, canonical, names = season({"Alpha Town": "Alpha"})
    result = align(observed, canonical, {}, names=names)
    assert result.reason == "ALIGNED" and result.competition_id == LEAGUE
    assert result.teams == {f"p{c[0]}": team(c) for c in CLUBS}
    assert len(result.fixtures) == len(observed)


def test_too_few_fixtures_prove_nothing() -> None:
    observed, canonical, names = season()
    result = align(observed[:4], canonical[:4], {}, names=names)
    assert result.competition_id is None and result.teams == {}


def test_two_qualifying_competitions_are_ambiguous() -> None:
    observed, canonical, names = season()
    _, other, _ = season(competition=uuid5(NAMESPACE, "copy"))
    result = align(observed, canonical + other, {}, names=names)
    assert result.reason == "AMBIGUOUS_COMPETITION" and result.competition_id is None


def test_an_earlier_admission_cannot_be_contradicted() -> None:
    observed, canonical, names = season()
    result = align(observed, canonical, {"pA": team("Bravo City")}, names=names)
    assert "pA" not in result.teams and result.reason != "ALIGNED"


def test_womens_team_never_aligns_with_mens_team() -> None:
    observed, canonical, names = season({"Alpha Town": "Alpha Town W"})
    result = align(observed, canonical, {}, names=names)
    assert "pA" not in result.teams
    assert category("Alpha Town W") == {"women"} and category("Ajax U21") == {"youth"}
    assert category("Jong Ajax") == {"reserve"} and category("Alpha Town") == frozenset()


def test_canonical_duplicate_team_is_never_mapped_but_does_not_block_others() -> None:
    observed, canonical, names = season()
    duplicate = uuid5(NAMESPACE, "Alpha Town duplicate")
    names[duplicate] = "Alpha Town"
    canonical = [
        Canonical(
            c.fixture_id, c.competition_id, duplicate, c.home_names, c.away, c.away_names, c.kickoff
        )
        if c.home == team("Alpha Town") and index % 2
        else c
        for index, c in enumerate(canonical)
    ]
    result = align(observed, canonical, {}, names=names)
    assert result.reason == "ALIGNED" and "pA" not in result.teams
    assert result.evidence["canonical_duplicate_teams"] == ["pA"]
    assert result.evidence["canonical_duplicate_team_groups"] == {
        "pA": sorted([str(team("Alpha Town")), str(duplicate)])
    }
    assert all("pA" not in (row.home, row.away) for row, _ in result.fixtures)


def test_final_played_on_another_date_moves_only_a_unique_unfinished_fixture() -> None:
    observed, canonical, _ = season()
    teams = {f"p{c[0]}": team(c) for c in CLUBS}
    played = observed[3]
    stale = replace(canonical[3], kickoff=played.kickoff - timedelta(days=2))
    pairs = [(fixture, True) for fixture in canonical[:3]] + [(stale, False)]
    moves = rescheduled(observed, {played.match}, pairs, teams, set())
    assert moves == [(played, stale)]
    # A finished copy, a second candidate, an unadmitted team or a move longer than
    # the revised-kickoff window leaves the fixture for identity review.
    assert rescheduled(observed, {played.match}, [(stale, True)], teams, set()) == []
    twin = replace(stale, fixture_id=uuid5(NAMESPACE, "twin"))
    assert (
        rescheduled(observed, {played.match}, [(stale, False), (twin, False)], teams, set()) == []
    )
    unadmitted = {k: v for k, v in teams.items() if k != played.home}
    assert rescheduled(observed, {played.match}, [(stale, False)], unadmitted, set()) == []
    far = replace(stale, kickoff=played.kickoff - timedelta(days=8))
    assert rescheduled(observed, {played.match}, [(far, False)], teams, set()) == []


def test_split_team_with_trusted_mapping_aligns_while_recording_duplicates() -> None:
    observed, canonical, names = season()
    duplicate = uuid5(NAMESPACE, "Alpha Town duplicate")
    names[duplicate] = "Alpha Town"
    updated_canonical = [
        Canonical(
            c.fixture_id, c.competition_id, duplicate, c.home_names, c.away, c.away_names, c.kickoff
        )
        if c.home == team("Alpha Town") and index % 2
        else c
        for index, c in enumerate(canonical)
    ]
    result = align(observed, updated_canonical, {"pA": team("Alpha Town")}, names=names)
    assert result.reason == "ALIGNED"
    assert result.teams["pA"] == team("Alpha Town")
    assert result.evidence["canonical_duplicate_teams"] == ["pA"]
