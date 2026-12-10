"""ProductFixtureSameEventV2 classification: the 19 November 2026 UEFA Women's
Champions League splits, the six 21 November homepage duplicates (Issue #496) and the
cases that must never merge."""

from __future__ import annotations

import time
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from football.product import fixture_same_event as same_event
from football.product.fixture_same_event import (
    AUTO_ELIGIBLE,
    CONFLICT,
    MIN_CORROBORATING_KICKOFFS,
    RESOLVED,
    REVIEW_REQUIRED,
    Facts,
    Member,
    TeamEvidence,
    classify,
    clusters,
    round_number,
    schedule_matches,
    scores_agree,
    slot_edges,
)
from psycopg.errors import DeadlockDetected

KICKOFF = datetime(2026, 11, 19, 20, tzinfo=UTC)
UWCL = UUID(int=1)
ARSENAL, LYON, OL_LYONNES = UUID(int=10), UUID(int=11), UUID(int=12)
SL_BENFICA, BENFICA_W, ROMA = UUID(int=20), UUID(int=21), UUID(int=22)
BARCELONA, SERVETTE_CHENOIS, SERVETTE_W = UUID(int=30), UUID(int=31), UUID(int=32)
TRUSTED_BOTH = {"api_football": True, "fotmob": True}


def member(
    fixture: int,
    home: tuple[UUID, str],
    away: tuple[UUID, str],
    *,
    verified: bool,
    providers: tuple[str, ...],
    status: str = "FINISHED",
    score: tuple[int, int] | None = None,
    competition: str = "UEFA Champions League Women",
) -> Member:
    return Member(
        fixture_id=UUID(int=1000 + fixture),
        competition_id=UWCL,
        competition=competition,
        kickoff_at=KICKOFF,
        home_team_id=home[0],
        home=home[1],
        away_team_id=away[0],
        away=away[1],
        status=status,
        home_score=score[0] if score else None,
        away_score=score[1] if score else None,
        result_score_basis="REGULATION_90" if status == "FINISHED" else "UNKNOWN",
        identity_status="VERIFIED" if verified else "PROVISIONAL",
        resolution_status=None,
        resolution_version=None,
        representative_fixture_id=None,
        has_history=verified,
        reversed=False,
        kickoff_precision="EXACT",
        providers=providers,
    )


def facts(
    providers: dict[UUID, dict[str, bool]],
    *,
    elsewhere: dict[tuple[UUID, datetime], set[UUID]] | None = None,
    met: set[frozenset[UUID]] | None = None,
) -> Facts:
    return Facts(providers, elsewhere or {}, met or set())


def arsenal_lyon() -> tuple[Member, Member, Facts]:
    verified = member(
        1,
        (ARSENAL, "Arsenal W"),
        (LYON, "Lyon W"),
        verified=True,
        providers=("api_football",),
        score=(0, 2),
    )
    provisional = member(
        2,
        (ARSENAL, "Arsenal W"),
        (OL_LYONNES, "OL Lyonnes (W)"),
        verified=False,
        providers=("fotmob",),
        status="LIVE",
        score=(0, 2),
    )
    known = facts(
        {ARSENAL: TRUSTED_BOTH, LYON: {"api_football": True}, OL_LYONNES: {"fotmob": False}}
    )
    return verified, provisional, known


def test_rebrand_lyon_resolves_to_the_verified_fixture() -> None:
    verified, provisional, known = arsenal_lyon()
    decision = classify([provisional, verified], known)
    assert decision["classification"] == AUTO_ELIGIBLE
    assert decision["reasons"] == []
    assert decision["representative_fixture_id"] == str(verified.fixture_id)


def test_servette_full_name_resolves_with_a_stale_live_score_below_the_final() -> None:
    verified = member(
        3,
        (BARCELONA, "Barcelona W"),
        (SERVETTE_CHENOIS, "Servette Chênois W"),
        verified=True,
        providers=("api_football",),
        score=(6, 0),
    )
    provisional = member(
        4,
        (BARCELONA, "Barcelona W"),
        (SERVETTE_W, "Servette (W)"),
        verified=False,
        providers=("fotmob",),
        status="LIVE",
        score=(4, 0),
    )
    known = facts({BARCELONA: TRUSTED_BOTH, SERVETTE_CHENOIS: {"api_football": True}})
    decision = classify([verified, provisional], known)
    assert decision["classification"] == AUTO_ELIGIBLE
    assert decision["representative_fixture_id"] == str(verified.fixture_id)


@pytest.mark.parametrize(
    ("roma", "expected", "reasons"),
    [
        (TRUSTED_BOTH, AUTO_ELIGIBLE, []),
        (
            {"api_football": True, "fotmob": False},
            REVIEW_REQUIRED,
            ["SHARED_TEAM_NOT_TRUSTED_FOR_EVERY_PROVIDER"],
        ),
    ],
)
def test_benfica_prefix_needs_the_shared_away_team_trusted_for_every_provider(
    roma: dict[str, bool], expected: str, reasons: list[str]
) -> None:
    verified = member(
        5,
        (SL_BENFICA, "SL Benfica W"),
        (ROMA, "Roma W"),
        verified=True,
        providers=("api_football",),
        score=(2, 3),
    )
    provisional = member(
        6,
        (BENFICA_W, "Benfica (W)"),
        (ROMA, "Roma W"),
        verified=False,
        providers=("fotmob",),
        status="LIVE",
        score=(2, 2),
    )
    decision = classify([verified, provisional], facts({ROMA: roma}))
    assert decision["classification"] == expected
    assert decision["reasons"] == reasons


def test_men_and_women_sides_never_merge() -> None:
    verified, provisional, known = arsenal_lyon()
    men = replace(provisional, away="Lyon", competition="Premier League")
    women = replace(verified, competition="Premier League")
    decision = classify([women, men], known)
    assert decision["classification"] == CONFLICT
    assert "TEAM_CATEGORY_MARKERS_DISAGREE" in decision["reasons"]


@pytest.mark.parametrize("name", ["Lyon U19", "Lyon B", "Lyon II"])
def test_youth_and_reserve_sides_never_merge_with_the_first_team(name: str) -> None:
    verified, provisional, known = arsenal_lyon()
    decision = classify(
        [
            replace(verified, competition="Ligue 1", away="Lyon"),
            replace(provisional, competition="Ligue 1", away=name),
        ],
        known,
    )
    assert decision["classification"] == CONFLICT


def test_one_provider_listing_both_teams_proves_two_clubs() -> None:
    """Lyon and Lyon-La Duchère are both listed by one provider: two clubs, not a rename."""
    verified, provisional, _ = arsenal_lyon()
    duchere = replace(provisional, away_team_id=UUID(int=13), away="Lyon-La Duchère W")
    known = facts(
        {
            ARSENAL: TRUSTED_BOTH,
            LYON: {"api_football": True, "fotmob": True},
            UUID(int=13): {"fotmob": False},
        }
    )
    decision = classify([verified, duchere], known)
    assert decision["classification"] == CONFLICT
    assert decision["reasons"] == ["ONE_PROVIDER_LISTS_BOTH_TEAMS"]


def test_teams_that_have_met_or_play_elsewhere_are_distinct() -> None:
    verified, provisional, known = arsenal_lyon()
    met = replace(known, met={frozenset((LYON, OL_LYONNES))})
    assert classify([verified, provisional], met)["reasons"] == ["DIFFERING_TEAMS_HAVE_MET"]
    busy = replace(known, elsewhere={(OL_LYONNES, KICKOFF): {UUID(int=99)}})
    assert classify([verified, provisional], busy)["reasons"] == [
        "DIFFERING_TEAM_PLAYS_ELSEWHERE_AT_KICKOFF"
    ]


def test_final_scores_that_disagree_block_the_merge() -> None:
    verified, provisional, known = arsenal_lyon()
    final = replace(provisional, status="FINISHED", away_score=1)
    decision = classify([verified, final], known)
    assert decision["classification"] == CONFLICT
    assert decision["reasons"] == ["SCORE_CONFLICT"]


def test_score_rules() -> None:
    verified, provisional, _ = arsenal_lyon()
    assert scores_agree(verified, provisional)
    assert not scores_agree(verified, replace(provisional, home_score=1))  # above the final
    assert scores_agree(replace(verified, status="LIVE"), replace(provisional, home_score=3))
    assert not scores_agree(
        verified, replace(provisional, status="FINISHED", result_score_basis="EXTRA_TIME")
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"kickoff_precision": "DATE_ONLY"}, "DATE_ONLY_KICKOFF"),
        (
            {"status": "POSTPONED", "home_score": None, "away_score": None},
            "UNSETTLED_FIXTURE_STATUS",
        ),
        ({"reversed": True}, "PREVIOUSLY_REVERSED"),
        ({"resolution_status": "AMBIGUOUS_QUARANTINED"}, "EXISTING_QUARANTINE"),
        (
            {"resolution_status": "DUPLICATE_RESOLVED", "representative_fixture_id": UUID(int=7)},
            "EXISTING_RESOLUTION",
        ),
        ({"resolution_status": "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"}, "EXISTING_QUARANTINE"),
        ({"identity_status": "VERIFIED"}, "TEAM_MERGE_REQUIRED"),
    ],
)
def test_uncertain_clusters_are_held_for_review(change: dict[str, object], reason: str) -> None:
    verified, provisional, known = arsenal_lyon()
    decision = classify([verified, replace(provisional, **change)], known)  # type: ignore[arg-type]
    assert decision["classification"] == REVIEW_REQUIRED
    assert reason in decision["reasons"]


def test_no_verified_member_and_stale_representative_are_held() -> None:
    verified, provisional, known = arsenal_lyon()
    unverified = replace(verified, identity_status="PROVISIONAL")
    assert classify([unverified, provisional], known)["reasons"] == ["NO_VERIFIED_MEMBER"]
    stale = replace(verified, status="SCHEDULED", home_score=None, away_score=None)
    final = replace(provisional, status="FINISHED")
    assert classify([stale, final], known)["reasons"] == ["REPRESENTATIVE_RESULT_NOT_FINAL"]


def test_one_to_many_cluster_resolves_only_with_one_verified_member() -> None:
    verified, provisional, known = arsenal_lyon()
    third = replace(
        provisional,
        fixture_id=UUID(int=1009),
        away_team_id=UUID(int=14),
        away="Olympique Lyonnais W",
        providers=("pitchapi",),
    )
    trusted = replace(
        known,
        providers={**known.providers, ARSENAL: {**TRUSTED_BOTH, "pitchapi": True}},
    )
    assert classify([verified, provisional, third], trusted)["classification"] == AUTO_ELIGIBLE
    assert classify([verified, provisional, third], known)["reasons"] == [
        "SHARED_TEAM_NOT_TRUSTED_FOR_EVERY_PROVIDER"
    ]


def test_already_resolved_cluster_is_reported_once() -> None:
    verified, provisional, known = arsenal_lyon()
    resolved = replace(
        provisional,
        resolution_status="DUPLICATE_RESOLVED",
        representative_fixture_id=verified.fixture_id,
    )
    decision = classify([verified, resolved], known)
    assert decision["classification"] == RESOLVED
    assert decision["representative_fixture_id"] == str(verified.fixture_id)


def test_slot_edges_pair_only_one_shared_side() -> None:
    later = KICKOFF + timedelta(days=7)
    rows = [
        (UWCL, KICKOFF, UUID(int=1), ARSENAL, LYON),
        (UWCL, KICKOFF, UUID(int=2), ARSENAL, OL_LYONNES),  # same home, other away
        (UWCL, KICKOFF, UUID(int=3), OL_LYONNES, ARSENAL),  # home and away flipped
        (UWCL, KICKOFF, UUID(int=4), BARCELONA, ROMA),  # unrelated fixture
        (UWCL, later, UUID(int=5), ARSENAL, OL_LYONNES),  # same clubs, another round
    ]
    assert slot_edges(rows) == [(UUID(int=1), UUID(int=2))]
    assert clusters([(UUID(int=2), UUID(int=1)), (UUID(int=3), UUID(int=2))]) == [
        [UUID(int=1), UUID(int=2), UUID(int=3)]
    ]


# -- 21 November 2026 homepage duplicates (Issue #496) --------------------------------------

SATURDAY = datetime(2026, 11, 21, 15, tzinfo=UTC)
PREMIER_LEAGUE, SERIE_A, SERIE_B = UUID(int=2), UUID(int=3), UUID(int=4)


def team(value: int) -> UUID:
    return UUID(int=5000 + value)


def fixture(
    number: int,
    home: tuple[UUID, str],
    away: tuple[UUID, str],
    *,
    competition: tuple[UUID, str],
    verified: bool,
    providers: tuple[str, ...],
    status: str = "FINISHED",
    score: tuple[int, int] | None = None,
    round_name: str | None = None,
) -> Member:
    base = member(
        number, home, away, verified=verified, providers=providers, status=status, score=score
    )
    return replace(
        base,
        competition_id=competition[0],
        competition=competition[1],
        kickoff_at=SATURDAY,
        round_name=round_name,
        has_history=verified and status == "FINISHED",
    )


def shared_schedule(*pairs: tuple[UUID, UUID]) -> dict[frozenset[UUID], TeamEvidence]:
    """Teams with the same side and final score at three other kickoffs, never apart."""
    kickoffs = frozenset(
        SATURDAY - timedelta(days=7 * week) for week in range(MIN_CORROBORATING_KICKOFFS + 1)
    )
    return {frozenset(pair): TeamEvidence(kickoffs, 0, False) for pair in pairs}


PL = (PREMIER_LEAGUE, "Premier League")
ARSENAL_PL = (team(1), "Arsenal")
NEWCASTLE, NEWCASTLE_UNITED_FC = (team(2), "Newcastle"), (team(3), "Newcastle United FC")


def newcastle_arsenal() -> tuple[Member, Member]:
    api = fixture(
        10,
        NEWCASTLE,
        ARSENAL_PL,
        competition=PL,
        verified=True,
        providers=("api_football",),
        score=(2, 2),
        round_name="Regular Season - 11",
    )
    fotmob = fixture(
        11,
        NEWCASTLE_UNITED_FC,
        ARSENAL_PL,
        competition=PL,
        verified=True,
        providers=("fotmob",),
        score=(2, 2),
    )
    return api, fotmob


def premier_league_facts(**teams: dict[frozenset[UUID], TeamEvidence]) -> Facts:
    trusted = {"api_football": True, "fotmob": True}
    return Facts({ARSENAL_PL[0]: trusted}, {}, set(), dict(teams.get("teams", {})))


def test_newcastle_pair_of_verified_fixtures_resolves_once_the_teams_share_a_schedule() -> None:
    api, fotmob = newcastle_arsenal()
    unproven = premier_league_facts()
    assert classify([api, fotmob], unproven)["reasons"] == ["TEAM_MERGE_REQUIRED"]
    proven = premier_league_facts(teams=shared_schedule((NEWCASTLE[0], NEWCASTLE_UNITED_FC[0])))
    decision = classify([fotmob, api], proven)
    assert decision["classification"] == AUTO_ELIGIBLE
    # Both are VERIFIED and final; the lower fixture ID wins the tie deterministically.
    assert decision["representative_fixture_id"] == str(api.fixture_id)


def test_coventry_pair_needs_more_than_this_kickoff_as_schedule_evidence() -> None:
    coventry, coventry_city = (team(4), "Coventry"), (team(5), "Coventry City FC")
    palace = (team(6), "Crystal Palace")
    api = fixture(
        12,
        coventry,
        palace,
        competition=PL,
        verified=True,
        providers=("api_football",),
        score=(3, 2),
    )
    fotmob = fixture(
        13,
        coventry_city,
        palace,
        competition=PL,
        verified=True,
        providers=("fotmob",),
        score=(3, 2),
    )
    trusted = {"api_football": True, "fotmob": True}
    only_here = Facts(
        {palace[0]: trusted},
        {},
        set(),
        {frozenset((coventry[0], coventry_city[0])): TeamEvidence(frozenset({SATURDAY}), 0, False)},
    )
    assert classify([api, fotmob], only_here)["reasons"] == ["TEAM_MERGE_REQUIRED"]
    proven = replace(only_here, teams=shared_schedule((coventry[0], coventry_city[0])))
    assert classify([api, fotmob], proven)["classification"] == AUTO_ELIGIBLE


def tottenham_ipswich() -> tuple[Member, Member, tuple[UUID, UUID], tuple[UUID, UUID]]:
    spurs, spurs_full = (team(7), "Tottenham"), (team(8), "Tottenham Hotspur")
    ipswich, ipswich_town = (team(9), "Ipswich"), (team(10), "Ipswich Town")
    fotmob = fixture(
        14, spurs, ipswich, competition=PL, verified=True, providers=("fotmob",), score=(2, 0)
    )
    pitch = fixture(
        15,
        spurs_full,
        ipswich_town,
        competition=PL,
        verified=False,
        providers=("pitchapi",),
        score=(2, 0),
    )
    return fotmob, pitch, (spurs[0], spurs_full[0]), (ipswich[0], ipswich_town[0])


def test_tottenham_split_on_both_sides_needs_both_teams_corroborated() -> None:
    fotmob, pitch, spurs, ipswich = tottenham_ipswich()
    both = Facts({}, {}, set(), shared_schedule(spurs, ipswich))
    decision = classify([fotmob, pitch], both)
    assert decision["classification"] == AUTO_ELIGIBLE
    assert decision["representative_fixture_id"] == str(fotmob.fixture_id)
    one = Facts({}, {}, set(), shared_schedule(spurs))
    assert classify([fotmob, pitch], one)["reasons"] == ["MEMBERS_NOT_PAIRWISE_LINKED"]


def test_both_sides_split_edges_need_both_team_pairs_schedule_matched() -> None:
    fotmob, pitch, spurs, ipswich = tottenham_ipswich()
    rows = [
        (PREMIER_LEAGUE, SATURDAY, fotmob.fixture_id, fotmob.home_team_id, fotmob.away_team_id),
        (PREMIER_LEAGUE, SATURDAY, pitch.fixture_id, pitch.home_team_id, pitch.away_team_id),
    ]
    matched = schedule_matches(shared_schedule(spurs, ipswich))
    assert slot_edges(rows, matched) == [(fotmob.fixture_id, pitch.fixture_id)]
    assert slot_edges(rows, schedule_matches(shared_schedule(spurs))) == []
    assert slot_edges(rows) == []


def test_schedule_matches_exclude_contradicted_or_provider_distinct_pairs() -> None:
    _, _, spurs, ipswich = tottenham_ipswich()
    agreeing = next(iter(shared_schedule(spurs).values())).agreeing
    assert (
        schedule_matches(
            {
                frozenset(spurs): TeamEvidence(agreeing, 1, False),  # played apart once
                frozenset(ipswich): TeamEvidence(agreeing, 0, True),  # one provider, two IDs
            }
        )
        == set()
    )


SA = (SERIE_A, "Serie A")
CAGLIARI = (team(11), "Cagliari")
COMO_API, COMO_FOTMOB = (team(12), "Como"), (team(13), "Como")


def como_cagliari() -> list[Member]:
    pitch = fixture(
        16,
        COMO_FOTMOB,
        CAGLIARI,
        competition=SA,
        verified=True,
        providers=("pitchapi",),
        status="SCHEDULED",
    )
    fotmob = fixture(
        17,
        COMO_FOTMOB,
        CAGLIARI,
        competition=SA,
        verified=False,
        providers=("fotmob",),
        score=(2, 0),
    )
    api = fixture(
        18,
        COMO_API,
        CAGLIARI,
        competition=SA,
        verified=True,
        providers=("api_football",),
        score=(2, 0),
        round_name="Regular Season - 12",
    )
    return [pitch, fotmob, api]


def test_como_same_name_triplicate_resolves_to_the_verified_final_fixture() -> None:
    members = como_cagliari()
    facts = Facts(
        {CAGLIARI[0]: {"api_football": True, "fotmob": True, "pitchapi": False}},
        {},
        set(),
        shared_schedule((COMO_API[0], COMO_FOTMOB[0])),
    )
    decision = classify(members, facts)
    assert decision["classification"] == AUTO_ELIGIBLE
    # The VERIFIED pitchapi copy never got its result; the final API-Football one serves.
    assert decision["representative_fixture_id"] == str(members[2].fixture_id)
    rows = [(SERIE_A, SATURDAY, m.fixture_id, m.home_team_id, m.away_team_id) for m in members]
    assert len(slot_edges(rows)) == 3
    assert clusters(slot_edges(rows)) == [sorted((m.fixture_id for m in members), key=str)]


def test_como_identical_copies_alone_need_no_schedule_evidence() -> None:
    pitch, fotmob, _ = como_cagliari()
    decision = classify(
        [pitch, replace(fotmob, status="SCHEDULED", home_score=None, away_score=None)],
        Facts({}, {}, set()),
    )
    assert decision["classification"] == AUTO_ELIGIBLE
    assert decision["representative_fixture_id"] == str(pitch.fixture_id)


def test_parma_roma_mixed_alias_triplicate_resolves_with_every_pair_linked() -> None:
    parma, parma_pitch = (team(14), "Parma"), (team(15), "Parma")
    roma_fotmob, roma_api, roma_pitch = (
        (team(16), "AS Roma"),
        (team(17), "AS Roma"),
        (
            team(18),
            "Roma",
        ),
    )
    fotmob = fixture(
        19,
        parma,
        roma_fotmob,
        competition=SA,
        verified=True,
        providers=("fotmob",),
        score=(1, 5),
        round_name="12",
    )
    api = fixture(
        20,
        parma,
        roma_api,
        competition=SA,
        verified=True,
        providers=("api_football",),
        score=(1, 5),
        round_name="Regular Season - 12",
    )
    pitch = fixture(
        21,
        parma_pitch,
        roma_pitch,
        competition=SA,
        verified=False,
        providers=("pitchapi",),
        score=(1, 5),
    )
    every_pair = shared_schedule(
        (parma[0], parma_pitch[0]),
        (roma_fotmob[0], roma_api[0]),
        (roma_fotmob[0], roma_pitch[0]),
        (roma_api[0], roma_pitch[0]),
    )
    facts = Facts({}, {}, set(), every_pair)
    decision = classify([fotmob, api, pitch], facts)
    assert decision["classification"] == AUTO_ELIGIBLE
    # No chain merging: without the two API-Football Roma links the pitchapi copy is held.
    del every_pair[frozenset((roma_api[0], roma_pitch[0]))]
    held = classify([fotmob, api, pitch], replace(facts, teams=every_pair))
    assert held["reasons"] == ["MEMBERS_NOT_PAIRWISE_LINKED"]


def ascoli_vicenza() -> tuple[list[Member], Facts]:
    ascoli = (team(19), "Ascoli")
    virtus, lr_vicenza, vicenza = (
        (team(20), "Vicenza Virtus"),
        (team(21), "LR Vicenza"),
        (
            team(22),
            "Vicenza",
        ),
    )
    sb = (SERIE_B, "Serie B")
    api = fixture(
        22,
        ascoli,
        virtus,
        competition=sb,
        verified=True,
        providers=("api_football",),
        score=(2, 2),
        round_name="Regular Season - 12",
    )
    stale = fixture(
        23,
        ascoli,
        lr_vicenza,
        competition=sb,
        verified=False,
        providers=("pitchapi",),
        status="SCHEDULED",
    )
    pitch = fixture(
        24, ascoli, vicenza, competition=sb, verified=False, providers=("pitchapi",), score=(2, 2)
    )
    facts = Facts(
        {
            ascoli[0]: {"api_football": True, "fotmob": True, "pitchapi": True},
            virtus[0]: {"api_football": True},
            lr_vicenza[0]: {"pitchapi": False},
            vicenza[0]: {"pitchapi": False},
        },
        {},
        set(),
    )
    return [api, stale, pitch], facts


def test_ascoli_three_aliases_resolve_although_pitchapi_lists_vicenza_twice() -> None:
    members, facts = ascoli_vicenza()
    decision = classify(members, facts)
    assert decision["classification"] == AUTO_ELIGIBLE
    assert decision["representative_fixture_id"] == str(members[0].fixture_id)


def test_a_provider_listing_both_teams_without_contradicting_itself_still_blocks() -> None:
    members, facts = ascoli_vicenza()
    api, stale, _ = members
    # The pitchapi LR Vicenza team is also known to API-Football under another ID.
    known = replace(
        facts,
        providers={
            **facts.providers,
            stale.away_team_id: {"pitchapi": False, "api_football": True},
        },
    )
    decision = classify([api, stale], known)
    assert decision["classification"] == CONFLICT
    assert "ONE_PROVIDER_LISTS_BOTH_TEAMS" in decision["reasons"]


def test_name_keyed_archives_listing_two_names_prove_nothing() -> None:
    verified, provisional, known = arsenal_lyon()
    archive = {"football_data_uk": False, "openfootball": False}
    providers = {
        **known.providers,
        LYON: {**known.providers[LYON], **archive},
        OL_LYONNES: {**known.providers[OL_LYONNES], **archive},
    }
    assert (
        classify([verified, provisional], replace(known, providers=providers))["classification"]
        == AUTO_ELIGIBLE
    )


def test_differing_rounds_and_schedules_that_part_are_conflicts() -> None:
    api, fotmob = newcastle_arsenal()
    proven = premier_league_facts(teams=shared_schedule((NEWCASTLE[0], NEWCASTLE_UNITED_FC[0])))
    other_round = replace(fotmob, round_name="Regular Season - 12")
    assert classify([api, other_round], proven)["reasons"] == ["ROUND_CONFLICT"]
    pair = frozenset((NEWCASTLE[0], NEWCASTLE_UNITED_FC[0]))
    apart = replace(proven, teams={pair: replace(proven.teams[pair], contradictions=2)})
    decision = classify([api, fotmob], apart)
    assert decision["classification"] == CONFLICT
    assert "DIFFERING_TEAMS_PLAY_APART" in decision["reasons"]


@pytest.mark.parametrize(
    ("left_round", "right_round"),
    [
        ("Apertura - 21", "Clausura - Round 21"),
        ("Group A Round 9", "Group B Round 9"),
        ("Quarter Final First Leg", "Quarter Final Second Leg"),
        ("Quarter Final Round 1", "Semi Final Round 1"),
        ("Custom format 21", "Custom format 22"),
    ],
)
def test_distinct_round_structure_blocks_same_event_resolution(
    left_round: str, right_round: str
) -> None:
    api, fotmob = newcastle_arsenal()
    proven = premier_league_facts(teams=shared_schedule((NEWCASTLE[0], NEWCASTLE_UNITED_FC[0])))
    decision = classify(
        [replace(api, round_name=left_round), replace(fotmob, round_name=right_round)], proven
    )
    assert decision["classification"] == CONFLICT
    assert decision["reasons"] == ["ROUND_CONFLICT"]


@pytest.mark.parametrize("right_round", ["Clausura - Round 21", None, "Round 22 Round 21"])
def test_compatible_round_evidence_keeps_existing_same_event_proof(
    right_round: str | None,
) -> None:
    api, fotmob = newcastle_arsenal()
    proven = premier_league_facts(teams=shared_schedule((NEWCASTLE[0], NEWCASTLE_UNITED_FC[0])))
    decision = classify(
        [
            replace(api, round_name="Clausura - 21"),
            replace(fotmob, round_name=right_round),
        ],
        proven,
    )
    assert decision["classification"] == AUTO_ELIGIBLE


def test_cluster_size_limit_and_existing_representative_is_kept() -> None:
    members, facts = ascoli_vicenza()
    api, stale, pitch = members
    attached = replace(
        stale,
        resolution_status="DUPLICATE_RESOLVED",
        resolution_version="ProductFixtureSameEventV1",
        representative_fixture_id=api.fixture_id,
    )
    decision = classify([api, attached, pitch], facts)
    assert decision["classification"] == AUTO_ELIGIBLE
    assert decision["representative_fixture_id"] == str(api.fixture_id)
    many = [
        replace(pitch, fixture_id=UUID(int=9000 + n), away_team_id=UUID(int=9100 + n))
        for n in range(8)
    ]
    assert "TOO_MANY_MEMBERS" in classify([api, *many], facts)["reasons"]


def test_round_numbers() -> None:
    assert round_number("Regular Season - 12") == round_number("12") == "12"
    assert round_number("Matchday 07") == "7"
    assert round_number("Final") is None
    assert round_number(None) is None


def test_slot_edges_link_identical_copies_but_not_flipped_or_later_meetings() -> None:
    later = SATURDAY + timedelta(days=140)
    rows = [
        (SERIE_A, SATURDAY, UUID(int=1), COMO_FOTMOB[0], CAGLIARI[0]),
        (SERIE_A, SATURDAY, UUID(int=2), COMO_FOTMOB[0], CAGLIARI[0]),  # identical copy
        (SERIE_A, SATURDAY, UUID(int=3), CAGLIARI[0], COMO_FOTMOB[0]),  # reversed fixture
        (SERIE_A, later, UUID(int=4), COMO_FOTMOB[0], CAGLIARI[0]),  # second meeting
    ]
    assert slot_edges(rows) == [(UUID(int=1), UUID(int=2))]


class _Transactions:
    """A connection whose transaction() blocks count how often they open."""

    def __init__(self) -> None:
        self.opened = 0

    def transaction(self) -> Any:
        self.opened += 1
        return nullcontext()


def test_a_deadlock_victim_is_retried_in_a_fresh_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)
    connection = _Transactions()
    outcomes: list[Exception | None] = [DeadlockDetected(), DeadlockDetected(), None]

    def work() -> str:
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome
        return "written"

    assert same_event.retry_deadlocks(connection, work) == "written"  # type: ignore[arg-type]
    assert connection.opened == 3


def test_a_persistent_deadlock_is_raised_after_the_last_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)
    connection = _Transactions()

    def work() -> None:
        raise DeadlockDetected()

    with pytest.raises(DeadlockDetected):
        same_event.retry_deadlocks(connection, work)  # type: ignore[arg-type]
    assert connection.opened == same_event.DEADLOCK_ATTEMPTS


def test_development_markers_compatible_in_senior_leagues_only() -> None:
    assert same_event.development_markers_compatible(frozenset({"RESERVE"}), frozenset({"U23"}))
    assert same_event.development_markers_compatible(frozenset({"RESERVE"}), frozenset({"U21"}))
    assert not same_event.development_markers_compatible(frozenset(), frozenset({"RESERVE"}))
    assert not same_event.development_markers_compatible(
        frozenset({"WOMEN"}), frozenset({"RESERVE"})
    )
    assert not same_event.development_markers_compatible(frozenset({"U19"}), frozenset({"RESERVE"}))
    assert not same_event.development_markers_compatible(
        frozenset({"RESERVE"}), frozenset({"U23"}), frozenset({"U23"})
    )


def test_season_conflicts_allows_stale_bounds_at_same_kickoff_only() -> None:
    from datetime import date

    anchor_comp = PL[0]
    base = replace(
        fixture(1, ARSENAL_PL, NEWCASTLE, competition=PL, verified=True, providers=("fotmob",)),
        anchor_competition_id=anchor_comp,
        season_id=UUID(int=1),
        season_start=date(2026, 7, 1),
        season_end=date(2026, 7, 10),
    )
    other = replace(
        base,
        fixture_id=UUID(int=2),
        season_id=UUID(int=2),
        season_start=None,
        season_end=None,
    )
    assert same_event._season_conflicts([base, other]) == []
    later = replace(other, kickoff_at=SATURDAY + timedelta(hours=24))
    assert same_event._season_conflicts([base, later]) == ["SEASON_CONFLICT"]
    # None anchor_competition_id falls back to competition_id, isolating distinct competitions
    no_anchor_a = replace(base, anchor_competition_id=None, competition_id=UUID(int=100))
    no_anchor_b = replace(later, anchor_competition_id=None, competition_id=UUID(int=101))
    assert same_event._season_conflicts([no_anchor_a, no_anchor_b]) == []
    assert "POSTPONED" in same_event._ELSEWHERE
