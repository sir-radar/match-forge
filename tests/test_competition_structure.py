"""Provider terminology is a structured observation, never identity proof."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest
from football.contracts.observations import (
    CompetitionObservationV1,
    EntityReference,
    FixtureObservationV1,
    ObservationProvenance,
    ObservationTime,
    ObservationVersions,
)
from football.product.competition_structure import (
    ContextStatus,
    ContextValue,
    FixtureCompetitionContext,
    Stage,
    StructureStatus,
    describe_fixture_structure,
    normalize_round,
    normalize_season,
)


@pytest.mark.parametrize(
    "label",
    ["Clausura - Round 21", "Clausura - 21", "Clausura - Jornada 21", "Claúsura – Matchday ２１"],
)
def test_clausura_round_terms_share_structure_but_retain_text(label: str) -> None:
    observation = normalize_round(label)
    assert observation.raw == label
    assert observation.status is StructureStatus.RECOGNIZED
    assert observation.stage is Stage.CLAUSURA
    assert observation.round_number == 21
    assert observation.leg is None


@pytest.mark.parametrize(
    "label",
    [
        "15",
        "Round 15",
        "Matchday 15",
        "Jornada 15",
        "Spieltag 15",
        "Journée 15",
        "тур 15",
        "Jornada ١٥",
    ],
)
def test_numbered_round_does_not_infer_stage(label: str) -> None:
    observation = normalize_round(label)
    assert observation.stage is None
    assert observation.round_number == 15
    assert observation.status is StructureStatus.RECOGNIZED


def test_stage_group_leg_and_round_are_independent() -> None:
    assert normalize_round("Apertura - Round 21").stage is Stage.APERTURA
    assert normalize_round("Regular Season - 15").stage is Stage.REGULAR_SEASON
    for label in ("Quarter Finals - First Leg", "Quarterfinals Leg 1", "1/4 Finals 1st Leg"):
        round_observation = normalize_round(label)
        assert round_observation.knockout_stage is Stage.QUARTER_FINAL
        assert round_observation.leg == 1
        assert round_observation.round_number is None
    assert normalize_round("Quarterfinals - Leg 2").leg == 2
    assert normalize_round("Group Phase - Group A - Jornada 7").group == "a"
    assert normalize_round("Group Stage - Group B - Matchday 7").group == "b"
    assert normalize_round("Zona Norte - Ronda 4").zone == "norte"


@pytest.mark.parametrize(
    ("label", "stage"),
    [
        ("Qualification Round 2", Stage.QUALIFICATION),
        ("Preliminary round 3", Stage.PRELIMINARY),
        ("Championship Group", Stage.CHAMPIONSHIP_GROUP),
        ("Relegation Group", Stage.RELEGATION_GROUP),
        ("Promotion Playoffs", Stage.PROMOTION_PLAYOFF),
        ("Relegation Playoffs", Stage.RELEGATION_PLAYOFF),
        ("Last 32", Stage.ROUND_OF_32),
        ("Round of 16", Stage.ROUND_OF_16),
        ("Semi-finals", Stage.SEMI_FINAL),
        ("Finals", Stage.FINAL),
        ("Third-place match", Stage.THIRD_PLACE),
    ],
)
def test_stage_recognition(label: str, stage: Stage) -> None:
    observation = normalize_round(label)
    assert (observation.stage or observation.knockout_stage) is stage


@pytest.mark.parametrize(
    "label",
    [
        "U21",
        "Division 2",
        "Round 0",
        "Final Leg 3",
        "Group B reserve",
        "Final 2",
        "Leg 1 2",
        "Group A 21",
        "Round −1",
        "-1",
        "- 1",
    ],
)
def test_unknown_descriptions_preserve_raw_and_do_not_invent_round(label: str) -> None:
    observation = normalize_round(label)
    assert observation.raw == label
    assert observation.status is StructureStatus.UNKNOWN
    assert observation.round_number is None


def test_missing_and_contradictory_descriptions_remain_distinct() -> None:
    assert normalize_round(None).status is StructureStatus.MISSING
    assert normalize_round("Apertura - Clausura - Round 21").status is StructureStatus.AMBIGUOUS
    assert normalize_round("Leg 1 - Second Leg").status is StructureStatus.AMBIGUOUS
    assert normalize_round("Group A - Group B").status is StructureStatus.AMBIGUOUS


def test_season_preserves_original_acquisition_key_and_scope() -> None:
    short = normalize_season("2026/27")
    full = normalize_season("2026/2027")
    assert short.years == full.years == (2026, 2027)
    assert short.raw == "2026/27"
    assert full.raw == "2026/2027"
    assert normalize_season("2026").years == (2026, 2026)
    assert normalize_season("2026 Clausura").stage is Stage.CLAUSURA
    assert normalize_season("2026 Apertura").stage is Stage.APERTURA
    assert normalize_season("2099/00").years == (2099, 2100)
    assert normalize_season("2026/29").status is StructureStatus.UNKNOWN
    assert normalize_season("season-2026-id").years is None
    assert normalize_season("2026 27").years is None
    assert normalize_season("2026 – 27").years == (2026, 2027)


def test_split_season_does_not_discard_knockout_or_replay() -> None:
    observation = normalize_round("Clausura - Quarter-final - Second Leg - Replay")
    assert observation.stage is Stage.CLAUSURA
    assert observation.knockout_stage is Stage.QUARTER_FINAL
    assert observation.leg == 2
    assert observation.replay is True
    assert observation.round_number is None
    assert normalize_round("Last 16 - Quarter-final").status is StructureStatus.AMBIGUOUS


def test_context_preserves_qualification_and_unknown_fields() -> None:
    context = FixtureCompetitionContext(
        gender=ContextValue(ContextStatus.VERIFIED, "WOMEN", "official:competition"),
        participant_category=ContextValue(ContextStatus.INFERRED, "RESERVE", "retained:label"),
        tier=ContextValue(ContextStatus.NOT_APPLICABLE, None, "official:tournament-format"),
    )
    assert context.edition_id is None
    assert context.gender is not None and context.gender.status is ContextStatus.VERIFIED
    assert context.tier is not None and context.tier.status is ContextStatus.NOT_APPLICABLE
    assert context.participant_category is not None
    assert context.participant_category.status is ContextStatus.INFERRED
    with pytest.raises(ValueError, match="evidence reference"):
        ContextValue(ContextStatus.VERIFIED, "WOMEN", "")


def test_composing_structure_preserves_existing_references_and_provenance() -> None:
    as_of = datetime(2026, 11, 25, tzinfo=UTC)
    provenance = ObservationProvenance("fotmob", "1000017471", UUID(int=1), UUID(int=2), "a" * 64)
    time = ObservationTime(observed_at=as_of, acquired_at=as_of, known_at=as_of)
    versions = ObservationVersions(adapter_version="1", normalizer_version="2")
    competition_ref = EntityReference("paraguay")
    fixture = FixtureObservationV1(
        provenance=provenance,
        time=time,
        versions=versions,
        fixture=EntityReference("1000017471"),
        competition=competition_ref,
        home_team=EntityReference("home"),
        away_team=EntityReference("away"),
        kickoff_at=as_of,
        status="SCHEDULED",
        kickoff_precision="EXACT",
        round="Clausura - Round 21",
        season_label="2026",
    )
    competition = CompetitionObservationV1(
        provenance=provenance,
        time=time,
        versions=versions,
        competition=competition_ref,
        name="Paraguay · Primera División",
        country="PY",
    )
    structure = describe_fixture_structure(fixture, competition=competition)
    assert structure == describe_fixture_structure(fixture, competition=competition)
    assert structure.observation is fixture
    assert fixture.provenance is provenance
    assert fixture.status == "SCHEDULED"
    assert structure.competition is competition
    assert structure.competition_name is not None
    assert structure.context is None
    assert structure.round.round_number == 21
    with pytest.raises(ValueError, match="different references"):
        describe_fixture_structure(
            fixture, competition=replace(competition, competition=EntityReference("other"))
        )
    with pytest.raises(ValueError, match="different references"):
        describe_fixture_structure(
            replace(fixture, competition=EntityReference("paraguay", UUID(int=3))),
            competition=replace(competition, competition=EntityReference("paraguay", UUID(int=4))),
        )


def test_group_labels_preserve_identity_bearing_characters() -> None:
    assert normalize_round("Group Á").group == "á"
    assert normalize_round("Group A").group == "a"
    assert normalize_round("Zone Øst").zone == "øst"
    assert normalize_round("Zone Ost").zone == "ost"
    championship = normalize_round("Championship Group A")
    assert championship.stage is Stage.CHAMPIONSHIP_GROUP
    assert championship.group == "a"
    relegation = normalize_round("Relegation Group B - Matchday 2")
    assert relegation.stage is Stage.RELEGATION_GROUP
    assert relegation.group == "b"
    assert relegation.round_number == 2
