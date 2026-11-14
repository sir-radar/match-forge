from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from football.product.identity_evidence import (
    FixtureIndex,
    Observation,
    ProviderMapping,
    VerifiedFixture,
    by_team,
    classify,
    collect_team_evidence,
    score_competition_mappings,
    score_team_mappings,
)

NS = UUID("6a1c1f1e-0000-4000-8000-000000000000")
KICKOFF = datetime(2026, 10, 3, 14, tzinfo=UTC)
LEAGUE = uuid5(NS, "league")
OTHER_LEAGUE = uuid5(NS, "other-league")


def team(name: str) -> UUID:
    return uuid5(NS, name)


def mapping(
    provider_id: str,
    canonical: str,
    *,
    trusted: bool = False,
    current: bool = True,
    corroborated: bool = True,
) -> ProviderMapping:
    return ProviderMapping(
        provider_id,
        uuid5(NS, "mapping:" + provider_id + ":" + str(current)),
        team(canonical),
        trusted,
        current,
        "deterministic",
        corroborated,
    )


def observation(
    match: str, home: str, away: str, day: int, score: tuple[int, int] = (1, 0)
) -> Observation:
    return Observation(match, "47", home, away, KICKOFF + timedelta(days=day), "FINISHED", *score)


def fixture(
    home: str,
    away: str,
    day: int,
    *,
    competition: UUID = LEAGUE,
    score: tuple[int, int] = (1, 0),
) -> VerifiedFixture:
    return VerifiedFixture(
        uuid5(NS, f"fixture:{home}:{away}:{day}"),
        competition,
        team(home),
        team(away),
        KICKOFF + timedelta(days=day),
        "FINISHED",
        *score,
    )


COMPETITIONS = {"47": LEAGUE}


def league(
    opponents: int = 3, subject_team: str = "Halifax"
) -> tuple[list[Observation], list[VerifiedFixture]]:
    """Provider team 100 plays trusted opponents 1..n; verified fixtures agree."""
    observations: list[Observation] = []
    fixtures: list[VerifiedFixture] = []
    for day in range(opponents):
        observations.append(observation(f"m{day}", "100", str(day + 1), day))
        fixtures.append(fixture(subject_team, f"T{day + 1}", day))
    return observations, fixtures


def trusted_opponents(count: int = 3) -> dict[str, list[ProviderMapping]]:
    return {str(n): [mapping(str(n), f"T{n}", trusted=True)] for n in range(1, count + 1)}


def test_repeated_anchored_evidence_admits_the_current_target() -> None:
    observations, fixtures = league()
    mappings = {"100": [mapping("100", "Halifax")], **trusted_opponents()}
    records = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(fixtures),
        COMPETITIONS,
    )
    assert records[0]["decision"] == "ADMIT"
    assert records[0]["reason"] == "CONFIRMS_CURRENT_TARGET"
    assert records[0]["supporting_matches"] == 3
    assert records[0]["anchored_matches"] == 3
    assert records[0]["round"] == 1


def test_two_matches_are_not_enough() -> None:
    observations, fixtures = league(2)
    mappings = {"100": [mapping("100", "Halifax")], **trusted_opponents(2)}
    record = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(fixtures),
        COMPETITIONS,
    )[0]
    assert (record["decision"], record["reason"]) == ("REVIEW", "INSUFFICIENT_REPEATED_EVIDENCE")


def test_names_and_dates_alone_never_count() -> None:
    """A verified fixture at the kickoff without the opponent's identity is no evidence."""
    observations, fixtures = league()
    mappings = {"100": [mapping("100", "Halifax")]}
    record = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(fixtures),
        COMPETITIONS,
    )[0]
    assert (record["decision"], record["reason"]) == ("REVIEW", "NO_VERIFIED_FIXTURE_EVIDENCE")


def test_kickoff_must_be_exact() -> None:
    observations, _ = league()
    shifted = [fixture("Halifax", f"T{day + 1}", day) for day in range(3)]
    shifted = [
        dataclasses.replace(item, kickoff_at=item.kickoff_at + timedelta(minutes=15))
        for item in shifted
    ]
    evidence = collect_team_evidence(
        "100",
        observations,
        FixtureIndex(shifted),
        {str(n): team(f"T{n}") for n in (1, 2, 3)},
        {},
        COMPETITIONS,
    )
    assert evidence.supports == []
    assert evidence.unmatched_anchored == 3


def test_side_must_match() -> None:
    observations, _ = league()
    reversed_sides = [fixture(f"T{day + 1}", "Halifax", day) for day in range(3)]
    evidence = collect_team_evidence(
        "100",
        observations,
        FixtureIndex(reversed_sides),
        {str(n): team(f"T{n}") for n in (1, 2, 3)},
        {},
        COMPETITIONS,
    )
    assert evidence.supports == []


def test_a_different_team_in_one_verified_fixture_rejects() -> None:
    observations, fixtures = league(4)
    fixtures[3] = fixture("Hartlepool", "T4", 3)
    mappings = {"100": [mapping("100", "Halifax")], **trusted_opponents(4)}
    record = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(fixtures),
        COMPETITIONS,
    )[0]
    assert (record["decision"], record["reason"]) == (
        "REJECT",
        "VERIFIED_FIXTURES_NAME_DIFFERENT_TEAMS",
    )
    assert record["conflicting_matches"] == 1


def test_score_conflict_blocks_admission() -> None:
    observations, fixtures = league()
    fixtures[0] = fixture("Halifax", "T1", 0, score=(0, 3))
    mappings = {"100": [mapping("100", "Halifax")], **trusted_opponents()}
    record = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(fixtures),
        COMPETITIONS,
    )[0]
    assert (record["decision"], record["reason"]) == ("REVIEW", "VERIFIED_FIXTURE_SCORE_CONFLICT")


def test_competition_must_be_consistent_at_least_once() -> None:
    observations, _ = league()
    elsewhere = [fixture("Halifax", f"T{d + 1}", d, competition=OTHER_LEAGUE) for d in range(3)]
    mappings = {"100": [mapping("100", "Halifax")], **trusted_opponents()}
    record = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(elsewhere),
        COMPETITIONS,
    )[0]
    assert record["decision"] == "REVIEW"


def test_closed_mapping_is_rejected_as_superseded() -> None:
    observations, fixtures = league()
    closed = mapping("100", "Halifax", current=False)
    mappings = {"100": [closed, mapping("100", "Halifax")], **trusted_opponents()}
    records = {
        item["mapping_id"]: item
        for item in score_team_mappings(
            mappings,
            [closed.mapping_id],
            by_team(observations),
            FixtureIndex(fixtures),
            COMPETITIONS,
        )
    }
    assert records[str(closed.mapping_id)]["reason"] == "MAPPING_CLOSED_SUPERSEDED"


def test_repoint_of_an_uncorroborated_target_is_admitted() -> None:
    observations, fixtures = league()
    orphan = mapping("100", "Halifax provider-only", corroborated=False)
    mappings = {"100": [orphan], **trusted_opponents()}
    record = score_team_mappings(
        mappings, [orphan.mapping_id], by_team(observations), FixtureIndex(fixtures), COMPETITIONS
    )[0]
    assert (record["decision"], record["reason"]) == ("ADMIT", "REPOINT_TO_VERIFIED_TEAM")
    assert record["target_canonical_id"] == str(team("Halifax"))


def test_repoint_of_a_corroborated_target_needs_review() -> None:
    observations, fixtures = league()
    other = mapping("100", "Hartlepool", corroborated=True)
    mappings = {"100": [other], **trusted_opponents()}
    record = score_team_mappings(
        mappings, [other.mapping_id], by_team(observations), FixtureIndex(fixtures), COMPETITIONS
    )[0]
    assert record["reason"] == "EVIDENCE_CONTRADICTS_CORROBORATED_CURRENT_TARGET"


def test_rounds_anchor_on_earlier_admissions_only() -> None:
    """200 only meets 100, which itself is admitted in round 1 from trusted opponents."""
    observations, fixtures = league()
    for day in range(3, 6):
        observations.append(observation(f"n{day}", "200", "100", day))
        fixtures.append(fixture(f"Opponent{day}", "Halifax", day))
    observations += [observation(f"x{day}", "200", str(day - 5), day) for day in range(6, 8)]
    fixtures += [fixture("Opponent", f"T{day - 5}", day) for day in range(6, 8)]
    mappings = {
        "100": [mapping("100", "Halifax")],
        "200": [mapping("200", "Opponent")],
        **trusted_opponents(),
    }
    scope = [mappings["100"][0].mapping_id, mappings["200"][0].mapping_id]
    records = {
        item["provider_entity_id"]: item
        for item in score_team_mappings(
            mappings, scope, by_team(observations), FixtureIndex(fixtures), COMPETITIONS
        )
    }
    assert records["100"]["round"] == 1
    # Matches 3-5 place "Opponent3..5", not "Opponent", against Halifax: they conflict.
    assert records["200"]["decision"] == "REJECT"


def test_mutual_evidence_alone_never_admits() -> None:
    observations, fixtures = [], []
    for day in range(4):
        observations.append(observation(f"m{day}", "100", str(day + 1), day))
        fixtures.append(fixture("Halifax", f"T{day + 1}", day))
    mappings = {
        "100": [mapping("100", "Halifax")],
        **{str(n): [mapping(str(n), f"T{n}")] for n in range(1, 5)},
    }
    record = score_team_mappings(
        mappings,
        [mappings["100"][0].mapping_id],
        by_team(observations),
        FixtureIndex(fixtures),
        COMPETITIONS,
    )[0]
    assert (record["decision"], record["reason"]) == ("REVIEW", "STRONG_EVIDENCE_TOO_FEW_ANCHORS")


def test_classify_without_evidence() -> None:
    from football.product.identity_evidence import Evidence

    result = classify(mapping("100", "Halifax"), Evidence())
    assert (result["decision"], result["target_canonical_id"]) == ("REVIEW", None)


def test_competition_repoint_requires_repeated_trusted_pairs() -> None:
    observations, fixtures = [], []
    for day in range(3):
        observations.append(observation(f"m{day}", str(day * 2 + 1), str(day * 2 + 2), day))
        fixtures.append(fixture(f"T{day * 2 + 1}", f"T{day * 2 + 2}", day))
    teams = {str(n): team(f"T{n}") for n in range(1, 7)}
    current = {"47": ProviderMapping("47", uuid5(NS, "c"), OTHER_LEAGUE, False, True, "x")}
    records = score_competition_mappings(
        ["47"], current, observations, FixtureIndex(fixtures), teams
    )
    assert (records[0]["decision"], records[0]["reason"]) == (
        "ADMIT",
        "REPOINT_TO_VERIFIED_COMPETITION",
    )
    fewer = score_competition_mappings(
        ["47"], current, observations[:2], FixtureIndex(fixtures), teams
    )
    assert fewer[0]["decision"] == "REVIEW"


def test_competition_split_across_verified_competitions_rejects() -> None:
    observations, fixtures = [], []
    for day in range(4):
        observations.append(observation(f"m{day}", str(day * 2 + 1), str(day * 2 + 2), day))
        fixtures.append(
            fixture(
                f"T{day * 2 + 1}",
                f"T{day * 2 + 2}",
                day,
                competition=OTHER_LEAGUE if day == 3 else LEAGUE,
            )
        )
    teams = {str(n): team(f"T{n}") for n in range(1, 9)}
    current = {"47": ProviderMapping("47", uuid5(NS, "c"), LEAGUE, False, True, "x")}
    record = score_competition_mappings(
        ["47"], current, observations, FixtureIndex(fixtures), teams
    )[0]
    assert record["decision"] == "REJECT"
