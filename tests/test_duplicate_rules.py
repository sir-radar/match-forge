"""Pure duplicate rules (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1) without a database."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from football.product import fixture_duplicate_reports as reports
from football.product import fixture_matchday_duplicates as matchday
from football.product.domain import similar_names
from football.product.fixture_same_event import Facts, Member, TeamEvidence, markers_disagree
from football.product.season_identity import season_key

same_day = reports._shared_team_same_day
ROOT, SEASON, OTHER_SEASON = UUID(int=1), UUID(int=2), UUID(int=3)
HOME, AWAY, AWAY_COPY, STRANGER = (UUID(int=n) for n in range(10, 14))
KICKOFF = datetime(2026, 12, 5, 15, tzinfo=UTC)


def _member(number: int, away: UUID, away_name: str, kickoff: datetime = KICKOFF,
            **changes: Any) -> Member:  # fmt: skip
    values: dict[str, Any] = {
        "fixture_id": UUID(int=100 + number), "competition_id": ROOT, "competition": "League",
        "kickoff_at": kickoff, "home_team_id": HOME, "home": "Rennes", "away_team_id": away,
        "away": away_name, "status": "SCHEDULED", "home_score": None, "away_score": None,
        "result_score_basis": "UNKNOWN", "identity_status": "PROVISIONAL",
        "resolution_status": None, "resolution_version": None,
        "representative_fixture_id": None, "has_history": False, "reversed": False,
        "kickoff_precision": "EXACT", "providers": ("fotmob",), "round_name": "Round 15",
    }  # fmt: skip
    values.update(changes)
    return Member(**values)


def _evidence(*members: Member, season: UUID = SEASON, kind: str = "LEAGUE",
              facts: Facts | None = None, nearby: bool = False) -> reports.Evidence:  # fmt: skip
    support = {
        member.fixture_id: {"competition_root": ROOT, "season_id": season if i else SEASON,
                            "competition_type": kind, "canonical_home": member.home_team_id,
                            "canonical_away": member.away_team_id}
        for i, member in enumerate(members)
    }  # fmt: skip
    return reports.Evidence(
        members=list(members), support=support,
        facts=facts or Facts(providers={}, elsewhere={}, met=set()),
        moved=set(), meetings=set(), reschedules={},
        nearby={UUID(int=999)} if nearby else set(),
    )  # fmt: skip


def test_names_are_similar_by_containment_or_shared_long_token() -> None:
    assert similar_names({"brest"}, {"brest"})
    assert similar_names({"stade brestois"}, {"stade brestois 29"})
    assert not similar_names({"brest"}, {"lorient"})


def test_one_shared_team_on_one_day_proves_one_occurrence() -> None:
    left = _member(1, AWAY, "Stade Brestois")
    right = _member(2, AWAY_COPY, "Stade Brestois 29", KICKOFF + timedelta(hours=2))
    evidence = _evidence(left, right)
    assert reports._shared_team_same_day(evidence, left, right)
    assert "SHARED_TEAM_SAME_DAY" in reports._pair_proofs(evidence, left, right)
    blockers, proofs = reports._kickoff_proof(evidence)
    assert "OCCURRENCE_UNPROVEN" not in blockers and "SHARED_TEAM_SAME_DAY" in proofs


def test_the_shared_team_proof_refuses_what_says_two_matches() -> None:
    left = _member(1, AWAY, "Stade Brestois")
    right = _member(2, AWAY_COPY, "Stade Brestois 29", KICKOFF + timedelta(hours=2))
    pair = frozenset((AWAY, AWAY_COPY))
    # Another season, teams that met, a contradicting schedule, dissimilar names,
    # different category markers, no shared side, or a cross-midnight cup tie.
    assert not reports._shared_team_same_day(
        _evidence(left, right, season=OTHER_SEASON), left, right
    )
    met = Facts(providers={}, elsewhere={}, met={pair})
    assert not reports._shared_team_same_day(_evidence(left, right, facts=met), left, right)
    contradicted = Facts(providers={}, elsewhere={}, met=set(),
                         teams={pair: TeamEvidence(frozenset(), 1, False)})  # fmt: skip
    assert not reports._shared_team_same_day(
        _evidence(left, right, facts=contradicted), left, right
    )
    stranger = _member(3, STRANGER, "Lorient", KICKOFF + timedelta(hours=2))
    assert not reports._shared_team_same_day(_evidence(left, stranger), left, stranger)
    reserve = _member(4, AWAY_COPY, "Stade Brestois II", KICKOFF + timedelta(hours=2))
    assert not reports._shared_team_same_day(_evidence(left, reserve), left, reserve)
    both = _member(5, AWAY, "Stade Brestois", KICKOFF + timedelta(hours=2))
    assert not reports._shared_team_same_day(_evidence(left, both), left, both)
    late = _member(6, AWAY_COPY, "Stade Brestois 29", KICKOFF + timedelta(hours=10))
    assert reports._shared_team_same_day(_evidence(left, late), left, late)
    assert not reports._shared_team_same_day(_evidence(left, late, kind="CUP"), left, late)
    assert not reports._shared_team_same_day(_evidence(left, late, nearby=True), left, late)


def test_dispositions_name_what_each_remaining_conflict_waits_for() -> None:
    assert matchday.disposition({"blockers": ["DIFFERING_TEAMS_HAVE_MET:x"]}) == "DISMISSED"
    assert matchday.disposition({"blockers": ["SCORE_CONFLICT"]}) == "OWNER_DECISION"
    assert matchday.disposition({"refusal": "PREVIOUSLY_REVERSED_DECISION:x"}) == "OWNER_DECISION"
    assert (
        matchday.disposition({"refusal": "AWAITING_EVIDENCE:NO_VERIFIED_MEMBER"})
        == "AWAITING_EVIDENCE"
    )
    assert matchday._bucket({"refusal": "UNCORROBORATED_TEAM_ALIAS:x"}) == (
        "UNCORROBORATED_TEAM_ALIAS"
    )
    assert matchday._bucket({}) == "TOO_MANY_COPIES"


def test_split_pairs_seed_r08_with_each_sides_ids() -> None:
    remaining = [{"fixtures": [
        {"home_team_id": str(HOME), "away_team_id": str(AWAY)},
        {"home_team_id": str(HOME), "away_team_id": str(AWAY_COPY)},
    ]}]  # fmt: skip
    assert matchday._split_pairs(remaining) == {tuple(sorted((AWAY, AWAY_COPY), key=str))}
    tally = matchday._Tally()
    tally.remaining = [{"disposition": "AWAITING_EVIDENCE"}, {"disposition": "OWNER_DECISION"}]
    tally.outcomes["RESOLVED"] = 3
    tally.dismissed.append({})
    assert matchday._dispositions(tally) == {
        "AWAITING_EVIDENCE": 1, "DISMISSED": 1, "OWNER_DECISION": 1, "RESOLVED": 3,
    }  # fmt: skip


def test_both_sides_may_be_aliases_only_in_the_same_slot() -> None:
    left = _member(1, AWAY, "RFC Wetteren", home="Mechelen II")
    right = _member(2, AWAY_COPY, "Wetteren", home="KV Mechelen 2", home_team_id=STRANGER)
    assert same_day(_evidence(left, right), left, right)
    later = _member(3, AWAY_COPY, "Wetteren", KICKOFF + timedelta(hours=1),
                    home="KV Mechelen 2", home_team_id=STRANGER)  # fmt: skip
    assert not same_day(_evidence(left, later), left, later)
    first_team = _member(4, AWAY_COPY, "Wetteren", home="KV Mechelen", home_team_id=STRANGER)
    assert not same_day(_evidence(left, first_team), left, first_team)


def _corroborated(left: UUID, right: UUID, **changes: Any) -> Facts:
    agreeing = frozenset(KICKOFF - timedelta(days=7 * n) for n in range(1, 5))
    evidence = TeamEvidence(**({"agreeing": agreeing, "contradictions": 0, "different": False}
                               | changes))  # fmt: skip
    return Facts(providers={}, elsewhere={}, met=set(), teams={frozenset((left, right)): evidence})


def test_a_reserve_side_under_its_own_name_needs_a_corroborated_schedule() -> None:
    reserve = _member(1, AWAY, "Mallorca", home="Celta de Vigo II")
    renamed = _member(2, AWAY, "Mallorca", home="Celta Fortuna", home_team_id=STRANGER)
    pair = [reserve, renamed]
    assert markers_disagree(pair, Facts(providers={}, elsewhere={}, met=set()), "home")
    assert not markers_disagree(pair, _corroborated(HOME, STRANGER), "home")
    assert markers_disagree(pair, _corroborated(HOME, STRANGER, contradictions=1), "home")
    # Women's and youth markers are never waived, whatever the schedules say.
    women = _member(3, AWAY, "Mallorca", home="Celta Women", home_team_id=STRANGER)
    assert markers_disagree([reserve, women], _corroborated(HOME, STRANGER), "home")
    youth = _member(4, AWAY, "Mallorca", home="Celta U19", home_team_id=STRANGER)
    assert markers_disagree([renamed, youth], _corroborated(HOME, STRANGER), "home")


def test_sweep_takes_current_days_first_then_history_backwards() -> None:
    today = date(2026, 12, 6)
    days = [date(2024, 1, 1), date(2026, 12, 7), date(2026, 12, 4), date(2025, 5, 1),
            date(2026, 12, 5), date(2026, 12, 7)]  # fmt: skip
    assert matchday.sweep_order(days, today) == [
        date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 7), date(2025, 5, 1),
        date(2024, 1, 1),
    ]  # fmt: skip


def test_parallel_season_rows_are_one_season_only_at_one_kickoff() -> None:
    """Beerschot VA v Gent, 3 November 2024: API-Football and Football-Data UK keep
    separate season rows of the Jupiler Pro League for the same slot."""
    left = _member(1, AWAY, "Stade Brestois")
    same_slot = _member(2, AWAY_COPY, "Stade Brestois 29")
    later = _member(3, AWAY_COPY, "Stade Brestois 29", KICKOFF + timedelta(hours=2))
    evidence = _evidence(left, same_slot, season=OTHER_SEASON)
    assert reports._one_season(evidence, left, same_slot, KICKOFF, KICKOFF)
    assert same_day(evidence, left, same_slot)
    moved = _evidence(left, later, season=OTHER_SEASON)
    assert not reports._one_season(moved, left, later, KICKOFF, later.kickoff_at)
    assert not same_day(moved, left, later)


def test_an_international_spelling_of_the_opponent_proves_one_occurrence() -> None:
    """Viborg v Sønderjyske and Viborg v Sonderjyske in one slot (7 December 2026)."""
    left = _member(1, AWAY, "Sønderjyske")
    right = _member(2, AWAY_COPY, "Sonderjyske")
    evidence = _evidence(left, right)
    assert "SHARED_TEAM_SAME_DAY" in reports._pair_proofs(evidence, left, right)
    assert reports._kickoff_proof(evidence)[0] == []


def test_a_differently_named_opponent_names_the_team_identity_gap() -> None:
    left = _member(1, AWAY, "Sønderjyske")
    right = _member(2, STRANGER, "Brøndby", KICKOFF + timedelta(hours=2))
    blockers = reports._kickoff_proof(_evidence(left, right))[0]
    assert blockers == ["OCCURRENCE_UNPROVEN", "TEAM_IDENTITY_UNPROVEN:away"]
    assert matchday.disposition({"blockers": blockers}) == "AWAITING_EVIDENCE"
    reserve = _member(3, AWAY_COPY, "Sønderjyske II")
    assert "SHARED_TEAM_SAME_DAY" not in reports._pair_proofs(
        _evidence(left, reserve), left, reserve
    )


@pytest.mark.parametrize(
    ("label", "first", "last", "key"),
    [
        ("2025-26", date(2025, 8, 8), date(2025, 11, 3), (2025, 2026, "")),
        ("2025-2026", date(2025, 8, 8), date(2026, 5, 17), (2025, 2026, "")),
        ("2025", date(2025, 8, 8), date(2026, 5, 17), (2025, 2026, "")),  # start-year label
        ("2026", date(2025, 8, 8), date(2026, 5, 17), (2025, 2026, "")),  # end-year label
        ("2025", date(2025, 3, 1), date(2025, 11, 30), (2025, 2025, "")),  # calendar season
        ("2024/2025 - Apertura", date(2024, 7, 1), date(2024, 12, 1), (2024, 2025, " - Apertura")),
        ("2025", date(2024, 3, 1), date(2026, 5, 1), None),  # fixtures of several seasons
        ("2025-26", date(2024, 8, 1), date(2026, 5, 1), None),  # outside its own years
        ("2025-27", date(2025, 8, 1), date(2026, 5, 1), None),
    ],
)
def test_season_keys_come_from_the_label_and_the_rows_own_fixtures(
    label: str, first: date, last: date, key: tuple[int, int, str] | None
) -> None:
    """CanonicalSeasonIdentityV1: never a July-to-June assumption; a row whose fixtures
    contradict its label is never merged."""
    assert season_key(label, first, last) == key
