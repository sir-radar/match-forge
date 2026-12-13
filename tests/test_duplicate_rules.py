"""Pure duplicate rules (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1) without a database."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from football.identity.names import similar_names
from football.product import fixture_duplicate_reports as reports
from football.product import fixture_matchday_duplicates as matchday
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
    # A warning the owner may accept needs the owner; a split team waits for R08.
    assert matchday.disposition({"refusal": "NEEDS_OWNER:EXISTING_QUARANTINE"}) == "OWNER_DECISION"
    assert (
        matchday.disposition({"refusal": "NEEDS_OWNER:UNCORROBORATED_TEAM_ALIAS"})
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


def _elsewhere(evidence: reports.Evidence, member: Member) -> reports.Evidence:
    """``member`` is filed under another competition root and its season."""
    filed = {"competition_root": UUID(int=9), "season_id": OTHER_SEASON}
    support = {
        **evidence.support,
        member.fixture_id: {**evidence.support[member.fixture_id], **filed},
    }
    return replace(evidence, support=support)


def test_one_pairing_on_one_day_is_one_match_under_two_competitions() -> None:
    """Cumnock v Dalbeattie Star, 9 December 2026: API-Football files it under the Lowland
    League, FotMob under "Highland / Lowland" (CROSS_COMPETITION_COPIES_V1)."""
    left = _member(1, AWAY, "Dalbeattie Star", providers=("api_football",))
    right = _member(2, AWAY, "Dalbeattie Star", competition_id=UUID(int=9),
                    competition="Highland / Lowland")  # fmt: skip
    assert reports._blockers(_elsewhere(_evidence(left, right), right)) == []
    women = replace(right, competition="Women's League")
    assert "TEAM_CATEGORY_MARKERS_DISAGREE" in reports._blockers(
        _elsewhere(_evidence(left, women), women)
    )
    next_day = replace(right, kickoff_at=KICKOFF + timedelta(days=1))
    assert {"DIFFERENT_COMPETITION_ROOTS", "DIFFERENT_SEASONS"} <= set(
        reports._blockers(_elsewhere(_evidence(left, next_day), next_day))
    )


def test_a_split_opponent_crosses_competitions_only_at_one_exact_kickoff() -> None:
    """Johnstone Burgh v Cumbernauld Colts, 9 December 2026: one side's club is split too."""
    left = _member(1, AWAY, "Johnstone Burgh", providers=("api_football",))
    right = _member(2, AWAY_COPY, "Johnstone Burgh", competition_id=UUID(int=9))
    evidence = _elsewhere(_evidence(left, right), right)
    assert reports._blockers(evidence) == []
    assert "SHARED_TEAM_SAME_DAY" in reports._kickoff_proof(evidence)[1]
    later = replace(right, kickoff_at=KICKOFF + timedelta(hours=1))
    assert "DIFFERENT_COMPETITION_ROOTS" in reports._blockers(
        _elsewhere(_evidence(left, later), later)
    )
    stranger = _member(3, STRANGER, "Pollok", competition_id=UUID(int=9))
    assert "OCCURRENCE_UNPROVEN" in reports._blockers(
        _elsewhere(_evidence(left, stranger), stranger)
    )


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


def _served(evidence: reports.Evidence, *unservable: Member) -> reports.Evidence:
    for member in evidence.members:
        evidence.support[member.fixture_id]["servable"] = member not in unservable
    return evidence


def test_survivor_must_be_servable_final_verified_and_hold_the_history() -> None:
    final = _member(1, AWAY, "Brest", status="FINISHED", home_score=2, away_score=1,
                    identity_status="VERIFIED", has_history=True)  # fmt: skip
    copy = _member(2, AWAY, "Brest", KICKOFF + timedelta(hours=3))
    evidence = _served(_evidence(final, copy), copy)
    assert reports._survivor_blockers(final, evidence) == []
    # The copy shares the final's teams: it may survive, and the final's history
    # follows the result the decision carries, but not from another kickoff.
    assert reports._survivor_blockers(copy, evidence) == [
        "SURVIVOR_CANNOT_BE_SERVED",
        "SURVIVOR_LACKS_FINAL_RESULT",
    ]
    stranger = _member(3, STRANGER, "Lorient", KICKOFF + timedelta(hours=3))
    assert reports._survivor_blockers(stranger, _served(_evidence(final, stranger))) == [
        "SURVIVOR_LACKS_FINAL_RESULT",
        "SURVIVOR_LACKS_HISTORY",
        "SURVIVOR_NOT_VERIFIED",
    ]
    # Shown at the final's kickoff, the copy would carry the result onto itself.
    assert "SURVIVOR_LACKS_FINAL_RESULT" not in reports._survivor_blockers(
        copy, evidence, kickoff=KICKOFF
    )
    predicted = replace(final, external_prediction_ids=(UUID(int=7),), status="SCHEDULED")
    unverified = replace(copy, identity_status="PROVISIONAL", home_team_id=HOME)
    assert "EXTERNAL_PREDICTIONS_NEED_VERIFIED_SURVIVOR" in reports._survivor_blockers(
        unverified, _served(_evidence(predicted, unverified))
    )


def test_pairs_with_conflicting_scores_reversed_teams_or_shared_providers_are_two_matches() -> None:
    final = _member(1, AWAY, "Brest", status="FINISHED", home_score=2, away_score=1)
    other_score = _member(2, AWAY, "Brest", status="FINISHED", home_score=0, away_score=0)
    assert "SCORE_CONFLICT" in reports._pair_blockers([final, other_score])
    reverse = _member(3, HOME, "Rennes", home_team_id=AWAY, home="Brest")
    assert "REVERSED_PAIRING_IS_ANOTHER_MEETING" in reports._pair_blockers([final, reverse])
    weeks_later = _member(4, AWAY, "Brest", KICKOFF + timedelta(days=8))
    assert reports._pair_blockers([final, weeks_later]) == ["PROVIDER_LISTS_SEPARATE_MATCHES"]
    other_source = replace(weeks_later, providers=("espn",))
    assert reports._pair_blockers([final, other_source]) == []


def test_placement_names_the_other_fixture_or_the_outside_survivor() -> None:
    left = _member(1, AWAY, "Brest")
    elsewhere = UUID(int=500)
    facts = Facts(
        providers={}, elsewhere={(HOME, KICKOFF): {elsewhere, left.fixture_id}}, met=set()
    )
    resolved = _member(2, AWAY, "Brest", resolution_status="DUPLICATE_RESOLVED",
                       representative_fixture_id=UUID(int=600))  # fmt: skip
    assert reports._placement_blockers([left, resolved], facts) == [
        f"TEAM_PLAYS_ANOTHER_FIXTURE_AT_KICKOFF:{elsewhere}",
        f"TEAM_PLAYS_ANOTHER_FIXTURE_AT_KICKOFF:{elsewhere}",
        f"ALREADY_SERVED_BY_FIXTURE_OUTSIDE_SELECTION:{UUID(int=600)}",
    ]


def test_warnings_list_what_the_owner_confirmation_accepts() -> None:
    left = _member(1, AWAY, "Brest", reversed=True)
    right = _member(2, AWAY_COPY, "Brest", KICKOFF + timedelta(hours=1),
                    kickoff_precision="DATE", status="POSTPONED")  # fmt: skip
    assert reports._warnings(_evidence(left, right)) == [
        "DIFFERENT_KICKOFFS",
        "SPLIT_TEAM_IDENTITY",
        "DATE_ONLY_KICKOFF",
        "UNSETTLED_FIXTURE_STATUS",
        "PREVIOUSLY_REVERSED_DECISION",
        "NO_VERIFIED_MEMBER",
    ]


def test_recommendation_prefers_the_final_history_holding_verified_copy() -> None:
    plain = _member(1, AWAY, "Brest", identity_status="VERIFIED")
    final = _member(2, AWAY, "Brest", status="FINISHED", home_score=1, away_score=0,
                    identity_status="VERIFIED")  # fmt: skip
    stranger = _member(3, STRANGER, "Lorient", status="FINISHED", has_history=True)
    # The unverified copy with other teams may not survive, whatever it holds.
    assert reports._recommend([plain, final, stranger]) is final
    assert reports._eligible([plain, stranger]) == [plain]
    assert reports._eligible([stranger]) == [stranger]


def test_predictions_keep_the_verified_copy_over_an_unverified_history() -> None:
    """Bulgarian Cup and Copa Chile, 10-12 December 2026 (#1184)."""
    scored: dict[str, Any] = {"status": "FINISHED", "home_score": 1, "away_score": 0}
    verified = _member(1, AWAY, "Brest", identity_status="VERIFIED", **scored)
    copy = _member(2, AWAY, "Brest", has_history=True, **scored)
    assert reports._recommend([verified, copy]) is copy
    held: tuple[tuple[dict[str, Any], str], ...] = (
        ({"has_forecasts": True}, "FORECASTS_NEED_VERIFIED_SURVIVOR"),
        (
            {"external_prediction_ids": (UUID(int=7),)},
            "EXTERNAL_PREDICTIONS_NEED_VERIFIED_SURVIVOR",
        ),
    )
    for changes, blocker in held:
        holder = replace(verified, **changes)
        assert reports._recommend([holder, copy]) is holder
        evidence = _served(_evidence(holder, copy))
        assert reports._survivor_blockers(holder, evidence) == []
        assert reports._survivor_blockers(copy, evidence) == [blocker]
    # An unverified copy's forecasts may follow an unverified survivor.
    forecasted = _member(3, AWAY, "Brest", has_forecasts=True)
    assert reports._survivor_blockers(copy, _served(_evidence(forecasted, copy))) == []


def test_recommendation_upgrades_provisional_rep_to_verified_and_prefers_soccerway() -> None:
    from football.product import fixture_same_event as same_event

    # Exact Roma vs Sporting CP regression: PitchAPI (lowest UUID, PROVISIONAL, UNIQUE)
    # previously absorbed Soccerway (PROVISIONAL, DUPLICATE_RESOLVED -> PitchAPI).
    # When FotMob (VERIFIED, round='6') joins, FotMob must be recommended — never the
    # ineligible PROVISIONAL PitchAPI copy.
    pitch = _member(
        1,
        AWAY_COPY,
        "Sporting CP",
        identity_status="PROVISIONAL",
        resolution_status="UNIQUE",
        providers=("pitchapi",),
        round_name=None,
    )
    soccerway = _member(
        2,
        AWAY,
        "Sporting CP",
        identity_status="PROVISIONAL",
        resolution_status="DUPLICATE_RESOLVED",
        representative_fixture_id=pitch.fixture_id,
        providers=("soccerway",),
        round_name=None,
    )
    fotmob = _member(
        3,
        AWAY,
        "Sporting CP",
        identity_status="VERIFIED",
        providers=("fotmob",),
        round_name="6",
    )
    assert reports._recommend([pitch, soccerway, fotmob]) is fotmob
    assert same_event.representative([pitch, soccerway, fotmob]) is fotmob
    reasons = same_event.recommendation_reasons(fotmob, [pitch, soccerway, fotmob])
    assert "VERIFIED_IDENTITY" in reasons
    assert "COMPLETE_ROUND" in reasons

    # Without a verified member, Soccerway beats PitchAPI even with a higher UUID.
    pitch_only = replace(pitch, resolution_status=None)
    sw_only = replace(soccerway, resolution_status=None, representative_fixture_id=None)
    assert reports._recommend([pitch_only, sw_only]) is sw_only
    assert same_event.representative([pitch_only, sw_only]) is sw_only
    assert "SOCCERWAY_AUTHORITY" in same_event.recommendation_reasons(
        sw_only, [pitch_only, sw_only]
    )


def test_alias_plan_skips_team_review_when_canonical_teams_already_match() -> None:
    pitch = _member(1, AWAY_COPY, "Sporting CP", identity_status="PROVISIONAL")
    fotmob = _member(2, AWAY, "Sporting CP", identity_status="VERIFIED")
    evidence = _evidence(pitch, fotmob)
    # Simulate explicit_crosswalk: pitch's AWAY_COPY already resolves to AWAY canonically.
    evidence.support[pitch.fixture_id]["canonical_away"] = AWAY
    evidence.support[fotmob.fixture_id]["canonical_away"] = AWAY
    plan = reports._alias_plan(fotmob, evidence)
    assert plan["alias_candidates"] == []
    assert plan["aliases"] == []
    assert reports._validate_owner("admin:session") == "admin:session"


def test_cross_kickoff_copies_are_one_occurrence_in_a_league_but_need_a_tie_in_a_cup() -> None:
    left = _member(1, AWAY, "Brest")
    right = _member(2, AWAY, "Brest", KICKOFF + timedelta(hours=20), round_name="Round 16")
    assert reports._cross_kickoff_occurrence(_evidence(left, right), left, right)
    cup = _evidence(left, right, kind="CUP")
    assert not reports._cross_kickoff_occurrence(cup, left, right)
    same_round = replace(right, round_name="Round 15")
    assert reports._cross_kickoff_occurrence(
        _evidence(left, same_round, kind="CUP"), left, same_round
    )
    assert not reports._cross_kickoff_occurrence(_evidence(left, right, nearby=True), left, right)
    assert not reports._cross_kickoff_occurrence(_evidence(left, left), left, left)
    assert not reports._cross_kickoff_occurrence(
        _evidence(left, right, season=OTHER_SEASON), left, right
    )


# Reschedules: an unfinished copy replayed as a final on another date (ProductFixtureRescheduleV1).
FINAL_ID = UUID(int=700)


def _stale(copy: str = "SCHEDULED", **final: Any) -> dict[str, Any]:
    twin = {"fixture_id": FINAL_ID, "kickoff_at": (KICKOFF + timedelta(days=3)).isoformat(),
            "status": "FINISHED", "same_season": True, "round_name": "Round 15",
            "home_score": 2, "away_score": 1} | final  # fmt: skip
    return {"fixture_id": UUID(int=701), "kickoff_at": KICKOFF, "status": copy,
            "round_name": "Round 15", "competition_type": "LEAGUE",
            "competition_id": ROOT, "same_orientation": [twin]}  # fmt: skip


@pytest.mark.parametrize(
    ("stale", "refusal"),
    [
        (_stale(), None),
        (_stale(status="SCHEDULED"), "NO_FINAL_TWIN"),
        (_stale(same_season=False), "OTHER_SEASON"),
        (_stale(kickoff_at=KICKOFF.isoformat()), "SAME_KICKOFF"),
        (_stale(kickoff_at=(KICKOFF + timedelta(days=8)).isoformat()), "OUTSIDE_SCHEDULED_WINDOW"),
        (_stale("POSTPONED", kickoff_at=(KICKOFF + timedelta(days=25)).isoformat()), None),
        (
            _stale("POSTPONED", kickoff_at=(KICKOFF + timedelta(days=31)).isoformat()),
            "OUTSIDE_POSTPONED_WINDOW",
        ),
        (
            _stale("POSTPONED", kickoff_at=(KICKOFF - timedelta(days=8)).isoformat()),
            "FINAL_BEFORE_POSTPONEMENT",
        ),
        (_stale(round_name="Round 16"), "ROUND_CONFLICT"),
    ],
)
def test_reschedule_twin_is_the_one_final_within_its_window(
    stale: dict[str, Any], refusal: str | None
) -> None:
    from football.product import fixture_reschedule as reschedule

    twin, found = reschedule._twin(stale)
    assert found == refusal and (twin is None) == (refusal is not None)


def test_reschedule_needs_one_same_orientation_fixture() -> None:
    from football.product import fixture_reschedule as reschedule

    stale = _stale()
    stale["same_orientation"].append(stale["same_orientation"][0] | {"fixture_id": UUID(int=702)})
    assert reschedule._twin(stale) == (None, "OTHER_SAME_ORIENTATION_FIXTURES")


def test_reschedule_refuses_what_the_copy_providers_say_and_needs_proof_outside_a_league() -> None:
    from football.product import fixture_reschedule as reschedule
    from football.product.fixture_reschedule import Native

    stale = _stale()
    twin, _ = reschedule._twin(stale)
    assert twin is not None
    twin["id"] = FINAL_ID
    later = KICKOFF + timedelta(days=30)
    final_native = Native("fotmob", "f1", "FINISHED", twin["kickoff_at"], (2, 1))

    def refusal(*copy: Native, now: datetime = KICKOFF + timedelta(days=4)) -> str | None:
        natives = {stale["fixture_id"]: list(copy), FINAL_ID: [final_native]}
        return reschedule._native_refusal(stale, twin, natives, now)

    assert refusal(Native("fotmob", "f2", "SCHEDULED", KICKOFF, (None, None))) == (
        "PROVIDER_LISTS_TWO_EVENTS:fotmob"
    )
    assert (
        refusal(Native("espn", "e1", "FINISHED", KICKOFF, (0, 0)))
        == "COPY_FINAL_SCORE_DIFFERS:espn"
    )
    assert refusal(Native("espn", "e1", "LIVE", KICKOFF, (0, 0))) == "COPY_OBSERVED_PLAYED:espn"
    assert (
        refusal(Native("espn", "e1", "SCHEDULED", later, (None, None)))
        == "COPY_STILL_UPCOMING:espn"
    )
    assert refusal(Native("fotmob", "f2", "POSTPONED", KICKOFF, (None, None))) is None
    # A copy native moved to the final's kickoff is positive proof; so is an equal round.
    moved = {stale["fixture_id"]: [Native("espn", "e1", None, twin["kickoff_at"], (None, None))]}
    assert reschedule._proof(stale, twin, moved) == "COPY_NATIVE_AT_FINAL_KICKOFF:espn"
    assert reschedule._proof(stale, twin, {}) == "EQUAL_ROUND"

    def paired(row: dict[str, Any], proof: str | None, **sets: set[UUID]) -> str | None:
        empty: dict[str, set[UUID]] = {"played": set(), "holders": set(), "repeating": set()}
        chosen = empty | sets
        found = chosen["played"], chosen["holders"], chosen["repeating"]
        return reschedule._paired_refusal(row, twin, {}, proof, KICKOFF, *found)

    copy = stale["fixture_id"]
    assert paired(stale, None) is None
    assert paired(stale, None, played={copy}) == "COPY_OBSERVED_PLAYED"
    assert paired(stale, None, holders={copy}) == reschedule.FORECASTS_ON_COPY
    assert paired(stale | {"competition_type": "CUP"}, None) == "NO_POSITIVE_PROOF_OUTSIDE_LEAGUE"
    assert paired(stale | {"competition_type": "CUP"}, "EQUAL_ROUND") is None
    assert paired(stale, None, repeating={ROOT}) == "COMPETITION_REPEATS_MEETINGS"


def test_competition_scoped_cli_parsers_and_recovery_request() -> None:
    from football.product import cli
    from football.product.result_recovery import RecoveryRequest

    comp_id = "11111111-1111-4111-8111-111111111111"
    parser = cli.build_parser()

    rec = parser.parse_args(
        ["recover-results", "--matchday", "2026-12-05", "--competition-id", comp_id]
    )
    dup = parser.parse_args(
        ["resolve-duplicates", "--matchday", "2026-12-05", "--competition-id", comp_id]
    )
    dates = parser.parse_args(
        ["correct-fixture-dates", "--matchday", "2026-12-05", "--competition-id", comp_id]
    )
    assert str(rec.competition_id) == comp_id
    assert str(dup.competition_id) == comp_id
    assert str(dates.competition_id) == comp_id

    req = RecoveryRequest(limit=8, competition_root=UUID(comp_id))
    assert req.competition_root == UUID(comp_id)
    assert not req.manual
