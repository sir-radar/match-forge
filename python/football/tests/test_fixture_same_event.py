"""ProductFixtureSameEventV1 classification: the 19 November 2026 UEFA Women's
Champions League splits and the cases that must never merge."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from football.product.fixture_same_event import (
    AUTO_ELIGIBLE,
    CONFLICT,
    RESOLVED,
    REVIEW_REQUIRED,
    Facts,
    Member,
    classify,
    clusters,
    scores_agree,
    slot_edges,
)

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
        ({"resolution_status": "UNIQUE"}, "MEMBER_HAS_ACTIVE_RESOLUTION"),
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
