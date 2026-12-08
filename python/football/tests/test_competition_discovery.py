from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

import pytest
from football.product.competition_discovery import (
    CurrentMapping,
    Fixture,
    Observation,
    _competition_records,
    _deduplicate_unscoped,
    _team_records,
    collect,
    names_agree,
)
from football.product.competition_identity import competition_name_key
from football.product.competition_structure import Stage, split_season_stage

START = datetime(2026, 9, 6, 14, tzinfo=UTC)
SERIE_C_A = uuid5(UUID(int=0), "serie-c-a")
SERIE_C_B = uuid5(UUID(int=0), "serie-c-b")
KEYS = {
    SERIE_C_A: competition_name_key("Serie C - Girone A"),
    SERIE_C_B: competition_name_key("Serie C - Girone B"),
}


def team(name: str) -> UUID:
    return uuid5(UUID(int=1), name)


def observation(
    number: int,
    home: str,
    away: str,
    *,
    competition: str = "Serie C Grp. A",
    native: str = "147",
    kickoff: datetime = START,
    score: tuple[int, int] | None = None,
) -> Observation:
    return Observation(
        provider_match_id=str(number),
        competition=native,
        competition_name=competition,
        home=f"t-{home}",
        home_name=home,
        away=f"t-{away}",
        away_name=away,
        kickoff_at=kickoff,
        status="FINISHED" if score else "SCHEDULED",
        home_score=score[0] if score else None,
        away_score=score[1] if score else None,
        snapshot_id=uuid4(),
    )


def fixture(
    home: str,
    away: str,
    *,
    competition: UUID = SERIE_C_A,
    competition_name: str = "Serie C - Girone A",
    kickoff: datetime = START,
    score: tuple[int, int] | None = None,
) -> Fixture:
    return Fixture(
        fixture_id=uuid4(),
        competition_id=competition,
        competition_name=competition_name,
        home=team(home),
        home_name=home,
        away=team(away),
        away_name=away,
        kickoff_at=kickoff,
        status="FINISHED" if score else "SCHEDULED",
        home_score=score[0] if score else None,
        away_score=score[1] if score else None,
    )


def by_kickoff(*fixtures: Fixture) -> dict[datetime, list[Fixture]]:
    result: dict[datetime, list[Fixture]] = {}
    for item in fixtures:
        result.setdefault(item.kickoff_at, []).append(item)
    return result


def rounds(
    pairs: list[tuple[str, str]],
    *,
    competition: str = "Serie C Grp. A",
    target: UUID = SERIE_C_A,
    target_name: str = "Serie C - Girone A",
    offset: int = 0,
) -> tuple[list[Observation], list[Fixture]]:
    observations, fixtures = [], []
    for index, (home, away) in enumerate(pairs):
        kickoff = START + timedelta(days=7 * index, hours=offset)
        observations.append(
            observation(100 * offset + index, home, away, competition=competition, kickoff=kickoff)
        )
        fixtures.append(
            fixture(home, away, competition=target, competition_name=target_name, kickoff=kickoff)
        )
    return observations, fixtures


GROUP_A = [("Ascoli", "Arezzo"), ("Arezzo", "Pineto"), ("Pineto", "Ascoli")]
GROUP_B = [("Vicenza", "Padova"), ("Padova", "Trento"), ("Trento", "Vicenza")]


def decide(
    observations: list[Observation],
    fixtures: list[Fixture],
    current: dict[tuple[str, str], CurrentMapping] | None = None,
) -> list[dict[str, object]]:
    evidence = collect(observations, by_kickoff(*fixtures))
    return _deduplicate_unscoped(_competition_records(evidence, current or {}, KEYS))


@pytest.mark.parametrize(
    ("source", "target", "agrees"),
    [
        ("Mamelodi Sundowns W", "Mamelodi Sundowns Women", True),
        ("AS FAR", "AS FAR Rabat", True),
        ("AS FAR", "FUS Rabat", False),
        ("FK Podgorica", "Buducnost Podgorica", False),
        ("Arsenal", "Arsenal W", False),
        ("Chelsea", "Chelsea U21", False),
        ("Dobrudzha Dobrich", "Dobrudzha", True),
    ],
)
def test_team_names_agree_only_within_one_category(source: str, target: str, agrees: bool) -> None:
    item = observation(1, source, "Opponent", competition="League")
    candidate = fixture(target, "Opponent", competition_name="League")
    assert names_agree(item, candidate) is agrees


def test_competition_markers_count_for_both_names() -> None:
    item = observation(1, "Mamelodi Sundowns", "AS FAR", competition="CAF Champions League Women")
    women = fixture(
        "Mamelodi Sundowns W", "FAR Rabat W", competition_name="CAF Women's Champions League"
    )
    men = fixture("Mamelodi Sundowns", "AS FAR", competition_name="CAF Champions League")
    assert names_agree(item, women)
    assert not names_agree(item, men)


def test_repeated_landings_in_one_competition_are_admitted_unscoped() -> None:
    observations, fixtures = rounds(GROUP_A)
    (record,) = decide(observations, fixtures)
    assert (record["decision"], record["write_scope"]) == ("ADMIT", "")
    assert record["target_canonical_id"] == str(SERIE_C_A)
    assert record["name_key_matches_target"] is True


def test_one_native_id_with_groups_in_different_competitions_is_admitted_per_scope() -> None:
    a_obs, a_fix = rounds(GROUP_A)
    b_obs, b_fix = rounds(
        GROUP_B,
        competition="Serie C Grp. B",
        target=SERIE_C_B,
        target_name="Serie C - Girone B",
        offset=1,
    )
    records = decide(a_obs + b_obs, a_fix + b_fix)
    assert {(r["write_scope"], r["decision"], r["target_canonical_id"]) for r in records} == {
        ("serie c grp a", "ADMIT", str(SERIE_C_A)),
        ("serie c grp b", "ADMIT", str(SERIE_C_B)),
    }


def test_stages_of_one_competition_share_one_unscoped_mapping() -> None:
    league, league_fix = rounds(GROUP_A, competition="Serie C Grp. A")
    playoff, playoff_fix = rounds(GROUP_A, competition="Serie C Playoff", offset=1)
    records = decide(league + playoff, league_fix + playoff_fix)
    assert [(r["write_scope"], r["decision"]) for r in records] == [("", "ADMIT")]


def test_too_few_landings_need_review() -> None:
    observations, fixtures = rounds(GROUP_A[:2])
    (record,) = decide(observations, fixtures)
    assert (record["decision"], record["reason"]) == (
        "REVIEW",
        "INSUFFICIENT_REPEATED_EVIDENCE",
    )


def test_a_single_scope_landing_in_two_competitions_is_rejected() -> None:
    observations, fixtures = rounds(GROUP_A)
    stray, stray_fix = rounds(
        [("Vicenza", "Padova")], target=SERIE_C_B, target_name="Serie C - Girone B", offset=2
    )
    (record,) = decide(observations + stray, fixtures + stray_fix)
    assert (record["decision"], record["reason"]) == ("REJECT", "LANDS_IN_DIFFERENT_COMPETITIONS")


def test_a_contradicting_final_score_is_rejected() -> None:
    observations, fixtures = rounds(GROUP_A)
    observations[0] = observation(0, "Ascoli", "Arezzo", score=(1, 0))
    fixtures[0] = fixture("Ascoli", "Arezzo", score=(0, 0))
    (record,) = decide(observations, fixtures)
    assert (record["decision"], record["reason"]) == ("REJECT", "SCORE_CONFLICT")


def test_two_fixtures_for_one_observation_need_review() -> None:
    observations, fixtures = rounds(GROUP_A)
    twin = fixture("Ascoli", "Arezzo", competition=SERIE_C_A)
    (record,) = decide(observations, [*fixtures, twin])
    assert (record["decision"], record["reason"]) == ("REVIEW", "AMBIGUOUS_LANDINGS")


def test_reversed_and_other_category_fixtures_never_land() -> None:
    observations, _ = rounds(GROUP_A)
    reversed_ = [
        fixture(f.away_name, f.home_name, kickoff=f.kickoff_at) for f in rounds(GROUP_A)[1]
    ]
    women = [
        fixture(f"{f.home_name} W", f"{f.away_name} W", kickoff=f.kickoff_at)
        for f in rounds(GROUP_A)[1]
    ]
    (record,) = decide(observations, reversed_ + women)
    assert (record["decision"], record["reason"]) == ("REVIEW", "NO_LANDED_VERIFIED_FIXTURES")


def test_a_trusted_mapping_is_confirmed_or_contradicted_never_replaced() -> None:
    observations, fixtures = rounds(GROUP_A)
    agrees = {("147", ""): CurrentMapping(uuid4(), SERIE_C_A, "", True)}
    differs = {("147", ""): CurrentMapping(uuid4(), SERIE_C_B, "", True)}
    assert decide(observations, fixtures, agrees)[0]["decision"] == "CONFIRMED"
    assert decide(observations, fixtures, differs)[0]["reason"] == "CONTRADICTS_TRUSTED_MAPPING"


def test_teams_are_admitted_only_from_admitted_scopes() -> None:
    observations, fixtures = rounds(GROUP_A)
    evidence = collect(observations, by_kickoff(*fixtures))
    records = {
        r["provider_team_id"]: r for r in _team_records(evidence, {("147", "serie c grp a")}, {})
    }
    assert {key: r["decision"] for key, r in records.items()} == {
        "t-Ascoli": "REVIEW",
        "t-Arezzo": "REVIEW",
        "t-Pineto": "REVIEW",
    }
    longer, longer_fix = rounds(GROUP_A + GROUP_A[::-1])
    evidence = collect(longer, by_kickoff(*longer_fix))
    records = {
        r["provider_team_id"]: r for r in _team_records(evidence, {("147", "serie c grp a")}, {})
    }
    assert records["t-Ascoli"]["decision"] == "ADMIT"
    assert records["t-Ascoli"]["target_canonical_id"] == str(team("Ascoli"))
    assert _team_records(evidence, set(), {}) == []


def test_a_trusted_team_with_a_duplicate_canonical_copy_is_confirmed_not_rejected() -> None:
    longer, longer_fix = rounds(GROUP_A + GROUP_A[::-1])
    copy = [
        Fixture(
            uuid4(),
            SERIE_C_A,
            "Serie C - Girone A",
            uuid5(UUID(int=2), "Ascoli copy"),
            "Ascoli",
            team("Arezzo"),
            "Arezzo",
            START + timedelta(days=70),
            "SCHEDULED",
            None,
            None,
        )
    ]
    extra = observation(99, "Ascoli", "Arezzo", kickoff=START + timedelta(days=70))
    evidence = collect([*longer, extra], by_kickoff(*longer_fix, *copy))
    trusted = {"t-Ascoli": CurrentMapping(uuid4(), team("Ascoli"), "", True)}
    records = {
        r["provider_team_id"]: r
        for r in _team_records(evidence, {("147", "serie c grp a")}, trusted)
    }
    assert records["t-Ascoli"]["decision"] == "CONFIRMED"
    assert records["t-Ascoli"]["other_canonical_targets"] == [
        str(uuid5(UUID(int=2), "Ascoli copy"))
    ]


CLAUSURA = uuid5(UUID(int=0), "paraguay-clausura")


@pytest.mark.parametrize(
    ("provider_name", "target_name", "decision"),
    [
        ("Division Profesional", "Division Profesional - Clausura", "REVIEW"),
        ("Division Profesional - Apertura", "Division Profesional - Clausura", "REVIEW"),
        ("Division Profesional - Clausura", "Division Profesional - Clausura", "ADMIT"),
        ("Division Profesional", "Division Profesional", "ADMIT"),
    ],
)
def test_an_aggregate_provider_competition_never_gains_a_split_stage(
    provider_name: str, target_name: str, decision: str
) -> None:
    observations, fixtures = rounds(
        GROUP_A, competition=provider_name, target=CLAUSURA, target_name=target_name
    )
    (record,) = decide(observations, fixtures)
    assert record["decision"] == decision
    if decision == "REVIEW":
        assert record["reason"] == "AGGREGATE_INTO_SPLIT_STAGE"


@pytest.mark.parametrize(
    ("name", "stage"),
    [
        ("Division Profesional - Clausura", Stage.CLAUSURA),
        ("Primera División: Apertura", Stage.APERTURA),
        ("Division Profesional", None),
        ("Apertura y Clausura", None),
        (None, None),
    ],
)
def test_split_season_stage_reads_one_stated_stage(name: str | None, stage: Stage | None) -> None:
    assert split_season_stage(name) == stage


def test_catalog_routes_read_every_way_a_source_names_one_competition() -> None:
    """#910: season-named, prefixed, accented, adjective-led, confederation-led and
    sponsor-renamed names find their one Soccerway route; categories never cross."""
    from football.product.competition_identity import competition_name_key
    from football.product.soccerway_recovery import _catalog_routes

    routes = [
        "austria/ofb-cup",
        "austria/ofb-cup-women",
        "turkey/1-lig",
        "switzerland/challenge-league",
        "czech-republic/chance-liga",
        "south-america/copa-libertadores",
        "south-america/copa-libertadores-women",
        "brazil/serie-b",
        "brazil/serie-c",
        "china/super-league",
    ]
    by_country: dict[str, list[Any]] = {}
    for route in routes:
        country, _, name = route.partition("/")
        by_country.setdefault(country, []).append(
            (route, competition_name_key(name.replace("-", " ")))
        )
    cases = [
        ("ÖFB Cup 2018/19", "Austria", [], {"austria/ofb-cup"}),
        ("Turkish 1. Lig 2019/20", "Turkey", [], {"turkey/1-lig"}),
        ("Swiss Challenge League 2019/20", "Switzerland", [], {"switzerland/challenge-league"}),
        ("CONMEBOL Libertadores", "International", [], {"south-america/copa-libertadores"}),
        ("Copa Libertadores Femenina", "World", [], {"south-america/copa-libertadores-women"}),
        ("Brasileiro Série B 2025", "Brazil", [], {"brazil/serie-b"}),
        ("China | Super League 2019", "China", [], {"china/super-league"}),
        # A sponsor name at another source, and a wrong country corrected by it.
        ("Czech Liga", "World", ["CZECH REPUBLIC: Chance Liga"], {"czech-republic/chance-liga"}),
        ("Russia 1. Division 2019/20", "Russia", [], set()),
    ]
    for name, scope, aliases, expected in cases:
        assert _catalog_routes(by_country, name, scope, aliases) == expected, name


def test_identity_listings_prefer_the_named_league_and_never_count_reserve_sides() -> None:
    """#910: a copy's clubs, spelled locally, find their league by distinctive words
    (Praha = Prague); a cup listing more of them loses to the league named like the
    copy; a club's reserve side never stands for it."""
    from collections import defaultdict

    from football.product.competition_redirects import clubs_agree, name_tokens
    from football.product.soccerway_recovery import _best_listings

    league = ["Slavia Prague", "Sparta Prague", "Viktoria Plzen", "Banik Ostrava"]
    cup = [*league, "Bohemians 1905", "Slovan Liberec"]
    reserves = [f"{club} B" for club in cup]
    clubs: dict[str, set[Any]] = defaultdict(set)
    for native, route, names in (
        ("L", "czech-republic/chance-liga", league),
        ("C", "czech-republic/mol-cup", cup),
        ("R", "czech-republic/cfl", reserves),
    ):
        for club in map(name_tokens, names):
            for word in club:
                if not word.startswith("#"):
                    clubs[word].add((native, route, club))
    copy = ["Slavia Praha", "Sparta Praha", "Viktoria Plzeň", "Baník Ostrava",
            "Bohemians Praha 1905", "Slovan Liberec"]  # fmt: skip
    assert _best_listings(copy, clubs, {"L"}) == [("czech-republic/chance-liga", "L")]
    assert _best_listings(copy, clubs, set()) == [("czech-republic/mol-cup", "C")]
    assert not clubs_agree(name_tokens("Slavia Praha"), name_tokens("Slavia Prague B"))


def test_competition_names_only_propose_a_redirect_within_one_scope_and_period() -> None:
    from datetime import date

    from football.product import competition_redirects as redirects

    def row(name: str, country: str, start: int, end: int) -> tuple[Any, ...]:
        return (name, name, country, None, date(2030, start, 1), date(2030, end, 1))

    league = row("Premier League", "England", 1, 6)
    copy = row("England Premier League 2030", "England", 3, 9)
    women = row("Premier League Women", "England", 1, 6)
    scottish = row("Premier League", "Scotland", 1, 6)
    later = row("Premier League", "", 7, 9)
    other = row("Championship", "England", 1, 6)
    proposed = redirects._proposals([league, copy, women, scottish, later, other])
    # The year and country words are dropped; a women's side, another country, a
    # later period or another name never proposes.
    assert (league, copy) in proposed and (copy, later) in proposed
    assert not any(women in pair or other in pair or scottish in pair for pair in proposed)


def test_a_copy_storing_local_times_as_utc_takes_the_root_kickoff_in_that_zone() -> None:
    from football.product import competition_redirects as redirects

    home, away = UUID(int=1), UUID(int=2)
    root = datetime(2030, 3, 1, 14, 0, tzinfo=UTC)  # 15:00 in Paris
    canonical: list[tuple[Any, ...]] = [
        (None, None, root + timedelta(days=d), home, away, "Alpha", "Beta", set(), set())
        for d in (0, 7, 14)
    ]
    copies = [
        (None, None, (root + timedelta(days=d, hours=1)), home, away, "Alpha", "Beta")
        for d in (0, 7, 14)
    ]
    slots, slip = redirects._slots(copies, canonical)
    assert slip is not None and datetime(2030, 3, 1, 15, tzinfo=ZoneInfo(slip)) == root
    assert slots == [row[2] for row in canonical]
    # A copy already right in UTC has no slip and keeps its kickoffs.
    assert redirects._slots(canonical, canonical) == ([row[2] for row in canonical], None)
    # A date-only copy takes the one same-day root kickoff sharing a team.
    date_only = datetime.combine(root.date(), time.max, tzinfo=UTC)
    dated = [(None, None, date_only, UUID(int=9), away, "Gamma", "Beta")]
    assert redirects._slots(dated, canonical) == ([root], None)
