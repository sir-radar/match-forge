from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid5

import pytest
from football.identity.names import normalize_team_name
from football.product.competition_identity import competition_markers
from football.product.external_match_context import (
    competition_context,
    competition_relation,
    country_key,
    match_name,
    name_form,
)
from football.product.external_prediction_matching import (
    POLICY_VERSION,
    CandidateFixture,
    CompetitionAliasEntry,
    Decision,
    ScheduleChange,
    SourcePrediction,
    TeamAliasEntry,
    TeamIndex,
    date_relation,
    decide,
)

COUNTRIES = frozenset(
    country_key(name)
    for name in ("England", "Spain", "Germany", "Wales", "World", "Czech-Republic", "Turkey")
)
DAY = date(2026, 10, 17)


def source(home: str = "Everton", away: str = "Chelsea", **changes: object) -> SourcePrediction:
    values: dict[str, object] = {
        "source_code": "matchoutlook",
        "prediction_date": DAY,
        "competition": "England Premier League",
        "home_team": home,
        "away_team": away,
    }
    values.update(changes)
    return SourcePrediction(**values)  # type: ignore[arg-type]


def fixture(
    home: str = "Everton",
    away: str = "Chelsea",
    *,
    kickoff: datetime = datetime(2026, 10, 17, 14, tzinfo=UTC),
    competition: str = "Premier League",
    country: str = "England",
    kind: str = "LEAGUE",
    division: int | None = 1,
    key: str | None = None,
    effective: str | None = None,
    resolution: str | None = None,
    identity: str = "VERIFIED",
    earlier: tuple[datetime, ...] = (),
) -> CandidateFixture:
    fixture_id = uuid5(UUID(int=0), key or f"{home}-{away}-{kickoff}-{competition}")
    return CandidateFixture(
        fixture_id=fixture_id,
        kickoff_at=kickoff,
        home_names=(home,),
        away_names=(away,),
        competition_name=competition,
        competition_country=country,
        competition_type=kind,
        division=division,
        identity_status=identity,
        effective_fixture_id=uuid5(UUID(int=0), effective) if effective else fixture_id,
        resolution_status=resolution,
        earlier_kickoffs=earlier,
        competition_id=uuid5(UUID(int=1), competition),
        season_id=uuid5(UUID(int=2), competition),
        home_team_id=uuid5(UUID(int=3), home),
        away_team_id=uuid5(UUID(int=3), away),
    )


def test_unique_fixture_matches_without_native_id() -> None:
    target = fixture()
    decision = decide(source(), [target, fixture("Arsenal", "Leeds")], COUNTRIES)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.fixture_id == target.fixture_id
    evidence = decision.evidence(source())
    assert evidence["policy_version"] == POLICY_VERSION
    assert evidence["candidates"][0]["home_rule"] == "EXACT"


@pytest.mark.parametrize(
    ("printed", "catalogue", "rule"),
    [
        ("Atl. Madrid", "Atletico Madrid", "VARIANT"),
        ("Sheffield Wednesd..", "Sheffield Wednesday", "VARIANT"),
        ("Ipswich", "Ipswich Town", "VARIANT"),
        ("1. FC Köln", "FC Koln", "EXACT"),
        ("AEK Athens", "AEK Athens FC", "EXACT"),
        ("Czechia", "Czech Republic", "EXACT"),
        ("Türkiye", "Turkey", "EXACT"),
        ("Man Utd", "Man United", "EXACT"),
        ("Inter", "Internazionale", "EXACT"),
        ("Madrid", "Atletico Madrid", None),
        ("Real Madrid", "Atletico Madrid", None),
        ("Dinamo B.", "Dinamo Zagreb", None),
        # Transliterations and digraph spellings of the same letter.
        ("Stabaek", "Stabæk", "EXACT"),
        ("Bodoe/Glimt", "Bodø/Glimt", "EXACT"),
        ("Borussia Moenchengladbach", "Borussia Mönchengladbach", "EXACT"),
        ("Asane", "Åsane", "EXACT"),
        # Club-form words, founding years and short club numbers.
        ("IK Sirius FK", "Sirius", "EXACT"),
        ("Stuttgart", "VfB Stuttgart", "EXACT"),
        ("VfL Wolfsburg", "Wolfsburg", "EXACT"),
        ("Aasane Fotball", "Åsane", "VARIANT"),
        ("SV 07 Elversberg", "SV Elversberg", "EXACT"),
        ("Ferencvaros", "Ferencvarosi TC", None),
        # English exonyms of the club's city.
        ("Bayern Munich", "Bayern München", "EXACT"),
        ("Rapid Vienna", "Rapid Wien", "EXACT"),
        ("Bayern Munich", "TSV 1860 München", None),
        ("Schalke 04", "Schalke", "EXACT"),
        ("Brighton & Hove Albion WFC", "Brighton W", "VARIANT"),
    ],
)
def test_team_name_variants(printed: str, catalogue: str, rule: str | None) -> None:
    assert match_name(name_form(printed), name_form(catalogue)) == rule


@pytest.mark.parametrize(
    ("printed", "catalogue"),
    [
        ("Torreense W", "Torreense"),
        ("Arsenal", "Arsenal Women"),
        ("Ukraine U19", "Ukraine"),
        ("Israel Under -19", "Israel U21"),
        ("Barcelona B", "Barcelona"),
        ("Jong Ajax", "Ajax"),
        ("Sunderland U21", "Sunderland"),
        ("Brighton WFC", "Brighton"),
    ],
)
def test_women_youth_and_reserve_sides_never_match_another_side(
    printed: str, catalogue: str
) -> None:
    assert match_name(name_form(printed), name_form(catalogue)) is None


def test_age_marker_spellings_agree() -> None:
    assert match_name(name_form("Israel Under -19"), name_form("Israel U19")) == "EXACT"
    assert match_name(name_form("Torreense W"), name_form("Torreense Women")) == "EXACT"


def test_same_name_in_another_country_is_a_competition_conflict() -> None:
    english = fixture("Rangers", "Celtic", competition="Premiership", country="Scotland")
    decision = decide(
        source("Rangers", "Celtic", competition="England Premier League"), [english], COUNTRIES
    )
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "COMPETITION_MISMATCH")


def test_cup_and_league_games_between_the_same_teams_are_separated() -> None:
    league = fixture(competition="Premier League", kind="LEAGUE")
    cup = fixture(
        competition="EFL Cup",
        kind="CUP",
        kickoff=datetime(2026, 10, 17, 19, tzinfo=UTC),
        division=None,
    )
    decision = decide(source(competition="England EFL Cup"), [league, cup], COUNTRIES)
    # The exact cup label and both teams contradict the league alternative.
    assert decision.classification == "CONTEXTUAL_MATCH"
    assert decision.fixture_id == cup.fixture_id
    assert {item.fixture.fixture_id for item in decision.candidates} == {
        league.fixture_id,
        cup.fixture_id,
    }


def test_reversed_orientation_needs_review() -> None:
    decision = decide(source("Chelsea", "Everton"), [fixture()], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "HOME_AWAY_REVERSED")


def test_publication_date_and_midnight_kickoffs() -> None:
    late = fixture(kickoff=datetime(2026, 10, 18, 1, 30, tzinfo=UTC))
    assert date_relation(source(), late) == "MIDNIGHT_ADJACENT"
    next_day = fixture(kickoff=datetime(2026, 10, 18, 15, tzinfo=UTC))
    decision = decide(source(competition="England"), [next_day], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "DATE_OFFSET")


def test_neighbouring_day_matches_only_in_the_named_competition() -> None:
    previous_day = fixture(kickoff=datetime(2026, 10, 16, 15, tzinfo=UTC))
    named = decide(source(competition="ENG Premier League"), [previous_day], COUNTRIES)
    assert (named.classification, named.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_ADJACENT_DAY")
    assert named.evidence(source())["date_relation"] == "ADJACENT_DAY"
    country_only = decide(source(competition="England"), [previous_day], COUNTRIES)
    assert (country_only.classification, country_only.reason) == ("NEEDS_REVIEW", "DATE_OFFSET")
    same_day = fixture(key="today")
    both = decide(source(competition="ENG Premier League"), [previous_day, same_day], COUNTRIES)
    assert (both.classification, both.reason) == ("NEEDS_REVIEW", "MULTIPLE_CANDIDATES")


def test_r2bet_day_uses_its_published_utc_plus_one_day() -> None:
    # 23:30 UTC on the 16th is 00:30 on the 17th in Lagos.
    kickoff = datetime(2026, 10, 16, 23, 30, tzinfo=UTC)
    assert date_relation(source(source_code="r2bet"), fixture(kickoff=kickoff)) == "SAME_DAY"
    assert date_relation(source(source_code="tips1960"), fixture(kickoff=kickoff)) == "SAME_DAY"
    assert date_relation(
        source(source_code="r2bet", prediction_date=date(2026, 10, 16)), fixture(kickoff=kickoff)
    ) == ("MIDNIGHT_ADJACENT")


def test_rescheduled_fixture_needs_review() -> None:
    moved = fixture(
        kickoff=datetime(2026, 11, 7, 14, tzinfo=UTC),
        earlier=(datetime(2026, 10, 17, 14, tzinfo=UTC),),
    )
    decision = decide(source(), [moved], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "RESCHEDULED_KICKOFF")


def test_verified_native_schedule_chain_preserves_occurrence_across_dates() -> None:
    old = datetime(2026, 10, 17, 14, tzinfo=UTC)
    proof = ScheduleChange(old, "fotmob", "native", UUID(int=1), UUID(int=2), UUID(int=3))
    moved = replace(
        fixture(kickoff=old + timedelta(days=20), earlier=(old,)), schedule_changes=(proof,)
    )
    decision = decide(source(), [moved], COUNTRIES)
    assert (decision.classification, decision.reason, decision.fixture_id) == (
        "CONTEXTUAL_MATCH",
        "UNIQUE_RESCHEDULED",
        moved.fixture_id,
    )
    assert decision.evidence(source())["candidates"][0]["schedule_change"] == proof.evidence()
    assert decide(source(), [moved, fixture()], COUNTRIES).reason == "MULTIPLE_CANDIDATES"
    assert decide(source(), [replace(moved, identity_status="PROVISIONAL")], COUNTRIES).reason == (
        "RESCHEDULED_KICKOFF"
    )
    other_date = source(source_kickoff_at=old + timedelta(hours=1))
    assert decide(other_date, [moved], COUNTRIES).fixture_id is None


def test_exact_source_kickoff_and_contradictory_kickoff() -> None:
    kickoff = datetime(2026, 10, 17, 14, tzinfo=UTC)
    assert date_relation(source(source_kickoff_at=kickoff), fixture()) == "EXACT_KICKOFF"
    wrong = source(source_kickoff_at=kickoff + timedelta(hours=3))
    decision = decide(wrong, [fixture()], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "KICKOFF_MISMATCH")


def test_two_plausible_fixtures_need_review() -> None:
    first = fixture(key="a")
    twin = fixture(key="b", kickoff=datetime(2026, 10, 17, 18, tzinfo=UTC))
    decision = decide(source(), [first, twin], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "MULTIPLE_CANDIDATES")
    assert len(decision.candidates) == 2


def test_resolved_duplicates_count_as_one_fixture() -> None:
    first = fixture(key="a", effective="real")
    twin = fixture(key="b", effective="real", resolution="DUPLICATE_RESOLVED")
    decision = decide(source(), [first, twin], COUNTRIES)
    assert decision.classification == "CONTEXTUAL_MATCH"
    assert decision.fixture_id == uuid5(UUID(int=0), "real")


def test_unresolved_duplicate_blocks_automatic_match() -> None:
    quarantined = fixture(resolution="AMBIGUOUS_QUARANTINED")
    decision = decide(source(), [quarantined], COUNTRIES)
    assert decision.reason == "CANONICAL_IDENTITY_UNRESOLVED"


def test_missing_competition_requires_exact_names() -> None:
    target = fixture("Atletico Madrid", "Sevilla", competition="La Liga", country="Spain")
    exact = decide(source("Atletico Madrid", "Sevilla", competition="N/A"), [target], COUNTRIES)
    assert exact.classification == "CONTEXTUAL_MATCH"
    # Single verified same-day fixture with one exact side and one variant side matches directly.
    one_variant = decide(source("Atl. Madrid", "Sevilla", competition="N/A"), [target], COUNTRIES)
    assert one_variant.classification == "CONTEXTUAL_MATCH"
    # Midnight-adjacent without competition still requires review.
    midnight_target = fixture(
        "Atletico Madrid",
        "Sevilla",
        competition="La Liga",
        country="Spain",
        kickoff=datetime(2026, 10, 18, 22, 30, tzinfo=UTC),
    )
    midnight = decide(
        source("Atletico Madrid", "Sevilla", competition="N/A", prediction_date=date(2026, 10, 19)),
        [midnight_target],
        COUNTRIES,
    )
    assert (midnight.classification, midnight.reason) == ("NEEDS_REVIEW", "WEAK_CORROBORATION")
    # PSV Eindhoven vs Vitesse Arnhem (Case B) with competition="N/A" matches Vitesse.
    psv_target = fixture(
        "PSV Eindhoven", "Vitesse", competition="KNVB Beker", country="Netherlands"
    )
    psv_decision = decide(
        source("PSV Eindhoven", "Vitesse Arnhem", competition="N/A"),
        [psv_target],
        COUNTRIES | {"netherlands"},
    )
    assert psv_decision.classification == "CONTEXTUAL_MATCH"
    assert psv_decision.fixture_id == psv_target.fixture_id
    labelled = decide(
        source("Atl. Madrid", "Sevilla", competition="ESP La Liga"), [target], COUNTRIES
    )
    assert labelled.classification == "CONTEXTUAL_MATCH"


def test_contradictory_source_evidence_needs_review() -> None:
    decision = decide(source(conflicting_evidence=True), [fixture()], COUNTRIES)
    assert (decision.classification, decision.reason) == (
        "NEEDS_REVIEW",
        "SOURCE_EVIDENCE_CONFLICT",
    )


@pytest.mark.parametrize(
    ("fixtures", "reason"),
    [
        ([], "NO_FIXTURES_FOR_DATE"),
        ([fixture("Arsenal", "Leeds")], "NO_CORRESPONDING_FIXTURE"),
        (
            [fixture("Everton", "Leeds", kickoff=datetime(2026, 10, 18, 15, tzinfo=UTC))],
            "ONE_TEAM_ONLY",
        ),
    ],
)
def test_unmatched_reasons(fixtures: list[CandidateFixture], reason: str) -> None:
    decision = decide(source(), fixtures, COUNTRIES)
    assert (decision.classification, decision.reason) == ("UNMATCHED", reason)


def test_missing_source_team_text() -> None:
    assert decide(source(home="--"), [fixture()], COUNTRIES).reason == "SOURCE_CONTEXT_MISSING"


@pytest.mark.parametrize(
    ("label", "name", "country", "kind", "division", "relation"),
    [
        ("SUI D1", "Super League", "Switzerland", "LEAGUE", 1, "COMPATIBLE"),
        ("SUI D1", "Super League", "Germany", "LEAGUE", 1, "CONFLICT"),
        ("GER D2", "2. Bundesliga", "Germany", "LEAGUE", 2, "COMPATIBLE"),
        ("GER D2", "Bundesliga", "Germany", "LEAGUE", 1, "CONFLICT"),
        ("ESP Copa del Rey", "Copa del Rey", "Spain", "CUP", None, "MATCH"),
        ("ESP Copa del Rey", "La Liga", "Spain", "LEAGUE", 1, "CONFLICT"),
        ("World", "UEFA Champions League", "World", "CUP", None, "COMPATIBLE"),
        ("England", "UEFA Champions League", "World", "CUP", None, "CONFLICT"),
        ("UEFA Nations League", "UEFA Nations League", "World", "CUP", None, "MATCH"),
        ("UEFA Nations League", "Premier League", "England", "LEAGUE", 1, "CONFLICT"),
        ("UEFA Europa League", "UEFA Europa League", "Europe", "CUP", None, "MATCH"),
        (
            "UEFA Europa Conference League",
            "UEFA Europa Conference League",
            "Europe",
            "CUP",
            None,
            "MATCH",
        ),
        ("ASEAN Club Championship", "ASEAN Club Championship", "Asia", "CUP", None, "MATCH"),
        ("England Premier League", "UEFA Europa League", "Europe", "CUP", None, "CONFLICT"),
        ("Premier League", "Premiership", "Wales", "LEAGUE", 1, "UNKNOWN"),
        ("N/A", "Premier League", "England", "LEAGUE", 1, "UNKNOWN"),
        ("Czech-Republic", "1. Liga", "Czech Republic", "LEAGUE", 1, "COMPATIBLE"),
    ],
)
def test_competition_relation(
    label: str, name: str, country: str, kind: str, division: int | None, relation: str
) -> None:
    context = competition_context(label, COUNTRIES | {country_key("Switzerland")})
    assert (
        competition_relation(
            context, name=name, country=country, competition_type=kind, division=division
        )
        == relation
    )


def test_one_exact_team_on_the_day_needs_review_not_a_match() -> None:
    decision = decide(source(), [fixture("Everton", "Leeds")], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "OPPONENT_UNCONFIRMED")
    assert decision.fixture_id is None


def test_provisional_copy_at_the_same_kickoff_uses_the_verified_record() -> None:
    verified = fixture(key="verified")
    copy = fixture(key="copy", identity="PROVISIONAL", competition="Premier League")
    quarantined = fixture(key="q", identity="PROVISIONAL", resolution="AMBIGUOUS_QUARANTINED")
    decision = decide(source(), [copy, verified, quarantined], COUNTRIES)
    assert (decision.classification, decision.reason) == (
        "CONTEXTUAL_MATCH",
        "UNIQUE_VERIFIED_TWIN",
    )
    assert decision.fixture_id == verified.fixture_id


@pytest.mark.parametrize(
    "rival",
    [
        fixture(key="second", identity="VERIFIED"),
        fixture(
            key="moved", identity="PROVISIONAL", kickoff=datetime(2026, 10, 17, 18, tzinfo=UTC)
        ),
    ],
)
def test_two_verified_or_moved_twins_need_review(rival: CandidateFixture) -> None:
    decision = decide(source(), [fixture(key="verified"), rival], COUNTRIES)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "MULTIPLE_CANDIDATES")


def test_decision_evidence_matches_the_cross_language_contract() -> None:
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    root = Path(__file__).resolve().parents[3]
    schema = json.loads(
        (root / "schemas/contracts/external-prediction-contextual-match-v1.schema.json").read_text()
    )
    validator = Draft202012Validator(schema)
    for decision in (
        decide(source(), [fixture()], COUNTRIES),
        decide(source(), [fixture(key="a"), fixture(key="b")], COUNTRIES),
        decide(source(), [fixture("Everton", "Leeds")], COUNTRIES),
        decide(source(), [], COUNTRIES),
        decide(source(native_contradicted=True), [fixture()], COUNTRIES),
        Decision("NEEDS_REVIEW", "SETTLEMENT_ASSOCIATION_REVIEW"),
    ):
        validator.validate(decision.evidence(source()))


CAF_DAY = date(2026, 11, 15)
CAF_KICKOFF = datetime(2026, 11, 15, 15, tzinfo=UTC)


def caf_source(
    competition: str = "Clubs CAF Champions League Women", **changes: object
) -> SourcePrediction:
    return source(
        "Mamelodi Sundowns",
        "AS Far Rabat",
        competition=competition,
        prediction_date=CAF_DAY,
        **changes,
    )


def caf_fixture(home: str, away: str, competition: str) -> CandidateFixture:
    return fixture(
        home,
        away,
        kickoff=CAF_KICKOFF,
        competition=competition,
        country="World",
        kind="CUP",
        division=None,
    )


WOMEN_CAF = caf_fixture("Mamelodi Sundowns W", "FAR Rabat W", "CAF Women's Champions League")
MEN_CAF = caf_fixture("Mamelodi Sundowns", "AS FAR", "CAF Champions League")


@pytest.mark.parametrize(
    ("text", "markers"),
    [
        ("Clubs CAF Champions League Women", {"WOMEN"}),
        ("Women's Super League", {"WOMEN"}),
        ("Liga F Femenino", {"WOMEN"}),
        ("Under 19 Bundesliga", {"U19"}),
        ("Premier League U21", {"U21"}),
        ("Liga II", set()),
        ("Serie B", set()),
        ("Regionalliga II", set()),
        ("Premier League", set()),
    ],
)
def test_competition_markers(text: str, markers: set[str]) -> None:
    assert competition_markers(text) == markers


def test_v3_women_competition_marks_unsuffixed_source_teams() -> None:
    """Mamelodi Sundowns vs AS Far Rabat, 'Clubs CAF Champions League Women'."""
    decision = decide(caf_source(), [MEN_CAF, WOMEN_CAF], COUNTRIES)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.fixture_id == WOMEN_CAF.fixture_id


def test_v3_women_pick_never_pairs_with_the_mens_fixture() -> None:
    decision = decide(caf_source(), [MEN_CAF], COUNTRIES)
    assert decision.classification == "UNMATCHED"
    assert decision.fixture_id is None


def test_v3_unmarked_competition_keeps_v2_decisions() -> None:
    decision = decide(caf_source("CAF Champions League"), [MEN_CAF, WOMEN_CAF], COUNTRIES)
    assert decision.fixture_id == MEN_CAF.fixture_id
    assert decide(caf_source("CAF Champions League"), [WOMEN_CAF], COUNTRIES).fixture_id is None


def test_v3_women_competition_with_unsuffixed_catalogue_names() -> None:
    target = caf_fixture("Mamelodi Sundowns", "FAR Rabat", "CAF Women's Champions League")
    decision = decide(caf_source(), [MEN_CAF, target], COUNTRIES)
    assert decision.fixture_id == target.fixture_id


def test_v3_same_city_club_is_not_the_opponent() -> None:
    """AS FAR and FUS Rabat are different clubs; the marker never widens names."""
    fus = caf_fixture("Mamelodi Sundowns W", "FUS Rabat W", "CAF Women's Champions League")
    assert decide(caf_source(), [fus], COUNTRIES).fixture_id is None


def test_v3_youth_competition_never_pairs_with_senior_sides() -> None:
    youth = fixture("Chelsea U19", "Arsenal U19", competition="U19 Premier League", division=None)
    senior = fixture("Chelsea", "Arsenal", key="senior")
    pick = source("Chelsea", "Arsenal", competition="England U19 Premier League")
    assert decide(pick, [senior, youth], COUNTRIES).fixture_id == youth.fixture_id
    assert decide(pick, [senior], COUNTRIES).fixture_id is None


@pytest.mark.parametrize(
    ("printed", "catalogue", "relation"),
    [
        ("Clubs CAF Champions League Women", "CAF Women's Champions League", "MATCH"),
        ("Serie C - Girone B", "Serie C Grp. B", "MATCH"),
        ("CAF Champions League", "CAF Women's Champions League", "COMPATIBLE"),
    ],
)
def test_reordered_competition_names_match(printed: str, catalogue: str, relation: str) -> None:
    context = competition_context(printed, COUNTRIES)
    assert (
        competition_relation(
            context, name=catalogue, country="Unknown", competition_type="CUP", division=None
        )
        == relation
    )


def test_premier_league_cup_identifies_unmarked_u21_teams() -> None:
    prediction = source(
        "Nottingham Forest..", "Newcastle United..", competition="Premier League Cup"
    )
    target = fixture(
        "Nottingham Forest U21",
        "Newcastle United U21",
        competition="Premier League Cup",
        kind="CUP",
    )
    decision = decide(prediction, [target], COUNTRIES)
    assert decision.fixture_id == target.fixture_id


def test_concacaf_names_match_scoped_national_variants() -> None:
    prediction = source(
        "French Guiana", "Saint Vincent", competition="International CONCACAF Nations League"
    )
    target = fixture(
        "French Guyana",
        "St. Vincent / Grenadines",
        competition="CONCACAF Nations League",
        country="World",
        kind="CUP",
    )
    decision = decide(prediction, [target], COUNTRIES)
    assert decision.fixture_id == target.fixture_id


@pytest.mark.parametrize("marker", ["", "U18", "U19", "U23", "Academy", "Reserves", "Women"])
def test_u21_cup_cannot_match_an_incompatible_team_category(marker: str) -> None:
    prediction = source(
        "Nottingham Forest..", "Newcastle United..", competition="Premier League Cup"
    )
    target = fixture(
        f"Nottingham Forest {marker}",
        f"Newcastle United {marker}",
        competition="Premier League Cup",
        kind="CUP",
    )
    assert decide(prediction, [target], COUNTRIES).fixture_id is None


def test_unknown_competition_category_retains_candidate_for_review() -> None:
    prediction = source("Forest", "Newcastle", competition="Youth Cup")
    target = fixture("Forest U21", "Newcastle U21", competition="Youth Cup", kind="CUP")
    decision = decide(prediction, [target], COUNTRIES)
    assert decision.reason == "TEAM_CATEGORY_UNCONFIRMED"
    assert decision.candidates[0].fixture.fixture_id == target.fixture_id


@pytest.mark.parametrize(
    ("home", "away"), [("Guyana", "Saint Vincent"), ("French Guiana", "Saint Lucia")]
)
def test_concacaf_variants_keep_distinct_national_teams(home: str, away: str) -> None:
    prediction = source(home, away, competition="International CONCACAF Nations League")
    target = fixture(
        "French Guyana",
        "St. Vincent / Grenadines",
        competition="CONCACAF Nations League",
        country="World",
        kind="CUP",
    )
    assert decide(prediction, [target], COUNTRIES).fixture_id is None


def test_explicit_conflicting_edition_cannot_associate() -> None:
    prediction = source(competition="England Premier League 2025/26")
    target = fixture(competition="Premier League 2026/27")
    decision = decide(prediction, [target], COUNTRIES)
    assert decision.reason == "COMPETITION_SEASON_UNCONFIRMED"
    assert (
        decide(
            source(competition="England Premier League 2026-2027"), [target], COUNTRIES
        ).fixture_id
        == target.fixture_id
    )


def test_named_competition_does_not_associate_to_a_different_catalogue_competition() -> None:
    prediction = source(competition="England FA Cup")
    target = fixture(competition="EFL Cup", kind="CUP")
    unrelated = fixture("Arsenal", "Leeds", competition="FA Cup", kind="CUP")
    decision = decide(prediction, [target, unrelated], COUNTRIES)
    assert decision.reason == "COMPETITION_UNCONFIRMED"


def test_adjacent_day_does_not_override_explicit_kickoff() -> None:
    target = fixture(kickoff=datetime(2026, 10, 18, 13, tzinfo=UTC))
    prediction = source(source_kickoff_at=datetime(2026, 10, 17, 14, tzinfo=UTC))
    assert decide(prediction, [target], COUNTRIES).reason == "KICKOFF_MISMATCH"


@pytest.mark.parametrize(
    ("competition", "country"),
    [
        ("UEFA Europa League", "Europe"),
        ("UEFA Europa Conference League", "Europe"),
        ("ASEAN Club Championship", "Asia"),
    ],
)
def test_continental_competitions_match_contextual_fixtures(competition: str, country: str) -> None:
    target = fixture("Home FC", "Away FC", competition=competition, country=country, kind="CUP")
    prediction = source("Home FC", "Away FC", competition=competition, source_code="soccervital")
    decision = decide(prediction, [target], COUNTRIES | {country_key(country)})
    assert decision.classification == "CONTEXTUAL_MATCH"
    assert decision.fixture_id == target.effective_fixture_id


def test_domestic_source_against_continental_fixture_is_competition_mismatch() -> None:
    target = fixture(
        "Home FC", "Away FC", competition="UEFA Europa League", country="Europe", kind="CUP"
    )
    prediction = source("Home FC", "Away FC", competition="England Premier League")
    decision = decide(prediction, [target], COUNTRIES | {"europe"})
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "COMPETITION_MISMATCH")


def test_contextual_catalogue_cache_reuses_countries_and_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import external_prediction_association as assoc

    countries_calls = 0
    window_calls = 0
    target = fixture("Home FC", "Away FC", competition="Premier League", country="England")

    def fake_countries(_cursor: object) -> frozenset[str]:
        nonlocal countries_calls
        countries_calls += 1
        return COUNTRIES

    def fake_candidates(_cursor: object, _start: date, _end: date) -> list[CandidateFixture]:
        nonlocal window_calls
        window_calls += 1
        return [target]

    monkeypatch.setattr(assoc, "load_countries", fake_countries)
    monkeypatch.setattr(assoc, "load_candidates", fake_candidates)
    monkeypatch.setattr(assoc, "source_facts", lambda _cursor, _pid: source("Home FC", "Away FC"))

    cache = assoc.ContextualCatalogueCache()
    cursor = MagicMock()
    assoc.contextual_decision(cursor, uuid4(), catalogue_cache=cache)
    assoc.contextual_decision(cursor, uuid4(), catalogue_cache=cache)
    assert countries_calls == 1
    assert window_calls == 1


@pytest.mark.parametrize(
    ("source_comp", "fixture_comp", "fixture_country"),
    [
        ("UEFA Champions League", "CAF Champions League", "Africa"),
        ("UEFA Europa League", "AFC Champions League Elite", "Asia"),
        ("CONMEBOL Libertadores", "UEFA Europa League", "Europe"),
        ("CONCACAF Champions Cup", "CONMEBOL Libertadores", "South America"),
        ("POL CUP", "Ekstraklasa", "Poland"),
        ("Nicaragua Primera Division Apertura", "Primera Division", "El Salvador"),
    ],
)
def test_cross_region_confederation_and_distinct_competitions_conflict(
    source_comp: str, fixture_comp: str, fixture_country: str
) -> None:
    countries = COUNTRIES | {
        "poland",
        "nicaragua",
        "el salvador",
        "europe",
        "africa",
        "asia",
        "south america",
    }
    target = fixture(
        "Home FC", "Away FC", competition=fixture_comp, country=fixture_country, kind="LEAGUE"
    )
    prediction = source("Home FC", "Away FC", competition=source_comp, source_code="soccervital")
    decision = decide(prediction, [target], countries)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "COMPETITION_MISMATCH")


def test_global_international_is_compatible_with_continental_but_not_domestic() -> None:
    countries = COUNTRIES | {"europe", "england"}
    euro = fixture(
        "Home FC", "Away FC", competition="UEFA Champions League", country="Europe", kind="CUP"
    )
    domestic = fixture(
        "Home FC", "Away FC", competition="Premier League", country="England", kind="LEAGUE"
    )
    pred = source("Home FC", "Away FC", competition="World")
    assert decide(pred, [euro], countries).classification == "CONTEXTUAL_MATCH"
    domestic_decision = decide(pred, [domestic], countries)
    assert (domestic_decision.classification, domestic_decision.reason) == (
        "NEEDS_REVIEW",
        "COMPETITION_MISMATCH",
    )


def test_distinct_womens_competitions_do_not_match() -> None:
    countries = COUNTRIES | {"europe"}
    target = fixture(
        "Home W", "Away W", competition="UEFA Europa Cup - Women", country="Europe", kind="CUP"
    )
    prediction = source("Home W", "Away W", competition="UEFA Champions League Woman")
    ctx = competition_context(prediction.competition, countries)
    assert (
        competition_relation(
            ctx,
            name=target.competition_name,
            country=target.competition_country,
            competition_type=target.competition_type,
            division=target.division,
        )
        == "COMPATIBLE"
    )
    # Different women's competitions must not produce a competition MATCH.
    assert decide(prediction, [target], countries).reason != "COMPETITION_MATCH"


@pytest.mark.parametrize(
    ("printed", "catalogue"),
    [
        ("OHiggins", "O'Higgins"),
        ("Inter Club dEscaldes", "Inter Club d'Escaldes"),
    ],
)
def test_elided_apostrophe_team_names_match_exact(printed: str, catalogue: str) -> None:
    assert match_name(name_form(printed), name_form(catalogue)) == "EXACT"


def test_reserve_u21_matches_reserve_without_matching_first_team() -> None:
    assert match_name(name_form("Jong PSV U21"), name_form("Jong PSV")) == "EXACT"
    assert match_name(name_form("Jong PSV U21"), name_form("PSV II")) == "EXACT"
    assert match_name(name_form("Jong PSV U21"), name_form("PSV")) is None
    assert match_name(name_form("PSV U21"), name_form("PSV II")) is None
    assert match_name(name_form("PSV U21"), name_form("PSV U19")) is None


def test_verified_twin_selects_verified_over_unredirected_provisional_copy() -> None:
    countries = COUNTRIES | {"spain"}
    verified = fixture(
        "Elche",
        "Sevilla",
        competition="La Liga",
        country="Spain",
        kind="LEAGUE",
        identity="VERIFIED",
        key="verified-elche-sevilla",
    )
    provisional = fixture(
        "Elche",
        "Sevilla",
        competition="LaLiga",
        country="Spain",
        kind="LEAGUE",
        identity="PROVISIONAL",
        key="provisional-elche-sevilla",
    )
    prediction = source("Elche", "Sevilla", competition="Spain La Liga", source_code="soccervital")
    decision = decide(prediction, [provisional, verified], countries)
    assert (decision.classification, decision.reason) == (
        "CONTEXTUAL_MATCH",
        "UNIQUE_VERIFIED_TWIN",
    )
    assert decision.fixture_id == verified.effective_fixture_id


def test_two_verified_reversed_fixtures_stay_in_review() -> None:
    countries = COUNTRIES | {"australia"}
    first = fixture(
        "Preston Lions",
        "South Melbourne",
        competition="Australian Championship",
        country="Australia",
        kind="LEAGUE",
        identity="VERIFIED",
        key="aus-1",
    )
    second = fixture(
        "South Melbourne",
        "Preston Lions",
        competition="Australian Championship",
        country="Australia",
        kind="LEAGUE",
        identity="VERIFIED",
        key="aus-2",
    )
    prediction = source(
        "Preston Lions",
        "South Melbourne",
        competition="Australia Australian Championship",
        source_code="soccervital",
    )
    decision = decide(prediction, [first, second], countries)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "MULTIPLE_CANDIDATES")


@pytest.mark.parametrize(
    ("printed", "catalogue"),
    [
        ("SCU Torreense", "Torreense"),
        ("Union Saint Gilloise", "Union St. Gilloise"),
        ("Dynamo Zagreb", "Dinamo Zagreb"),
        ("Paphos", "Pafos"),
        ("RB Salzburg", "Red Bull Salzburg"),
    ],
)
def test_orthographic_team_variants_match_exact(printed: str, catalogue: str) -> None:
    assert match_name(name_form(printed), name_form(catalogue)) == "EXACT"


def test_quarantined_reversed_rival_is_excluded_when_straight_verified_exists() -> None:
    countries = COUNTRIES | {"australia"}
    straight = fixture(
        "Preston Lions",
        "South Melbourne",
        competition="Australian Championship",
        country="Australia",
        kind="LEAGUE",
        identity="VERIFIED",
        key="aus-straight",
    )
    quarantined_reversed = fixture(
        "South Melbourne",
        "Preston Lions",
        competition="Australian Championship",
        country="Australia",
        kind="LEAGUE",
        identity="VERIFIED",
        resolution="IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED",
        key="aus-reversed",
    )
    prediction = source(
        "Preston Lions",
        "South Melbourne",
        competition="Australia Australian Championship",
        source_code="soccervital",
    )
    decision = decide(prediction, [straight, quarantined_reversed], countries)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.fixture_id == straight.effective_fixture_id


def test_canonical_alias_entries_respect_provider_scope_and_validity_dates() -> None:
    target = replace(
        fixture(
            "FC Iberia 1999",
            "FK Crvena Zvezda",
            competition="UEFA Europa Conference League",
            country="Europe",
            kind="CUP",
        ),
        home_aliases=(
            TeamAliasEntry(
                name="Saburtalo Tbilisi",
                alias_kind="CLUB_RENAME",
                provenance="club_rename_2024",
                valid_from=date(2020, 1, 1),
                valid_to=date(2026, 12, 31),
                scope="COMPETITION",
                competition_id=uuid5(UUID(int=1), "UEFA Europa Conference League"),
            ),
            TeamAliasEntry(
                name="ProviderOnlyLabel",
                provider_code="other_source",
                alias_kind="PROVIDER_LABEL",
                provenance="scoped",
                scope="COMPETITION",
                competition_id=uuid5(UUID(int=1), "UEFA Europa Conference League"),
            ),
        ),
    )
    prediction = source(
        "Saburtalo Tbilisi",
        "Crvena Zvezda",
        competition="Europa Conference League",
        source_code="predictz",
    )
    decision = decide(prediction, [target], COUNTRIES)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.candidates[0].home_alias_provenance == (
        "COMPETITION:CLUB_RENAME:club_rename_2024"
    )

    # Provider-scoped alias does not apply to a different source.
    wrong_provider = source(
        "ProviderOnlyLabel",
        "Crvena Zvezda",
        competition="Europa Conference League",
        source_code="predictz",
    )
    assert decide(wrong_provider, [target], COUNTRIES).classification == "NEEDS_REVIEW"

    # Expired alias is ignored.
    expired = replace(
        target,
        home_aliases=(
            TeamAliasEntry(
                name="Saburtalo Tbilisi",
                alias_kind="CLUB_RENAME",
                provenance="expired",
                valid_to=date(2025, 12, 31),
                scope="COMPETITION",
                competition_id=uuid5(UUID(int=1), "UEFA Europa Conference League"),
            ),
        ),
    )
    assert decide(prediction, [expired], COUNTRIES).classification == "NEEDS_REVIEW"


def test_reserve_jeugd_and_arabic_article_variants() -> None:
    assert "RESERVE" in name_form("Jeugd KAA Gent B").markers
    assert match_name(name_form("Gent"), name_form("Gent U23")) is None
    assert match_name(name_form("Gent W"), name_form("Gent U23")) is None
    assert match_name(name_form("Diriyah Club"), name_form("Al Diriyah")) == "VARIANT"
    assert match_name(name_form("Ittihad Jeddah"), name_form("Al-Ittihad FC")) == "VARIANT"


def test_cross_country_named_competition_does_not_block_compatible_league() -> None:
    countries = COUNTRIES | {"azerbaijan"}
    azerbaijan = fixture(
        "Qabala",
        "Kapaz",
        competition="Premyer Liqa",
        country="Azerbaijan",
        kind="LEAGUE",
        key="az-1",
    )
    england = fixture(
        "Everton",
        "Chelsea",
        competition="Premier League",
        country="England",
        kind="LEAGUE",
        key="eng-1",
    )
    prediction = source(
        "Gabala",
        "FC Kapaz",
        competition="Azerbaijan Premier League",
        source_code="predictz",
    )
    # With alias "Gabala" -> "Qabala", English Premier League must not cause
    # COMPETITION_UNCONFIRMED.
    azerbaijan_with_alias = replace(
        azerbaijan,
        home_aliases=(
            TeamAliasEntry(
                name="Gabala",
                alias_kind="TRANSLITERATION",
                provenance="az",
                scope="COMPETITION",
                competition_id=azerbaijan.competition_id,
            ),
        ),
    )
    decision = decide(prediction, [azerbaijan_with_alias, england], countries)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")


def test_ranked_prefers_verified_exact_over_provisional_variant_without_competition() -> None:
    countries = COUNTRIES | {"netherlands"}
    rep_id = uuid5(UUID(int=9), "roda-rep")
    provisional_variant = replace(
        fixture(
            "Roda JC Kerkrade",
            "Den Bosch",
            competition="Eerste Divisie",
            country="Netherlands",
            identity="PROVISIONAL",
            resolution="DUPLICATE_RESOLVED",
            key="roda-prov",
        ),
        effective_fixture_id=rep_id,
    )
    verified_exact = replace(
        fixture(
            "Roda",
            "Den Bosch",
            competition="Eerste Divisie",
            country="Netherlands",
            identity="VERIFIED",
            key="roda-ver",
        ),
        fixture_id=rep_id,
        effective_fixture_id=rep_id,
    )
    prediction = source("Roda", "Den Bosch", competition="", source_code="freesupertips_eu")
    decision = decide(prediction, [provisional_variant, verified_exact], countries)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.fixture_id == rep_id


def test_verified_twin_accepts_compatible_identical_competition() -> None:
    countries = COUNTRIES | {"vietnam"}
    verified = fixture(
        "Nam Dinh",
        "Song Lam Nghe An",
        competition="V.League 1",
        country="Vietnam",
        identity="VERIFIED",
        key="vn-ver",
    )
    provisional = fixture(
        "Nam Định",
        "Song Lam Nghe An",
        competition="V.League 1",
        country="Vietnam",
        identity="PROVISIONAL",
        resolution="UNIQUE",
        key="vn-prov",
    )
    prediction = source(
        "Nam Dinh",
        "Song Lam Nghe An",
        competition="Vietnam V League",
        source_code="predictz",
    )
    decision = decide(prediction, [verified, provisional], countries)
    assert (decision.classification, decision.reason) == (
        "CONTEXTUAL_MATCH",
        "UNIQUE_VERIFIED_TWIN",
    )
    assert decision.fixture_id == verified.effective_fixture_id


def test_distinct_club_conflict_diagnosis_blocks_auto_merge_and_validates_schema() -> None:
    import json

    import jsonschema
    from football.identity.names import normalize_team_name

    countries = COUNTRIES | {"azerbaijan"}
    cand = fixture(
        "Xankəndi FK",
        "Gancabasar",
        competition="Birinci Dasta",
        country="Azerbaijan",
        identity="PROVISIONAL",
        key="az-xank",
    )
    cebrayil_id = uuid5(UUID(int=7), "cebrayil")
    gancabasar_id = cand.away_team_id
    assert gancabasar_id is not None
    known_teams = {
        normalize_team_name("Cəbrayıl"): (cebrayil_id,),
        normalize_team_name("Gancabasar"): (gancabasar_id,),
    }
    prediction = source(
        "Xankəndi FK",
        "Cəbrayıl",
        competition="Azerbaijan Birinci Dasta",
        source_code="soccervital",
    )
    decision = decide(prediction, [cand], countries, known_teams=known_teams)
    assert (decision.classification, decision.reason) == ("NEEDS_REVIEW", "OPPONENT_UNCONFIRMED")
    assert decision.diagnosis is not None
    assert decision.diagnosis["category"] == "DISTINCT_CLUB_CONFLICT"
    assert decision.diagnosis["recommended_action"] == "DO_NOT_MERGE_DISTINCT_CLUBS"
    assert decision.diagnosis["distinct_known_team_ids"] == [str(cebrayil_id)]

    schema_path = (
        Path(__file__).resolve().parents[3]
        / "schemas"
        / "contracts"
        / "external-prediction-contextual-match-v1.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(decision.evidence(prediction), schema)


def alias(target: CandidateFixture, name: str, scope: str, **changes: object) -> TeamAliasEntry:
    """A reviewed alias of the fixture's home club, scoped to that fixture's context."""
    values: dict[str, object] = {
        "name": name,
        "scope": scope,
        "provenance": "reviewed",
        "club": frozenset({target.home_team_id}),
        "competition_id": target.competition_id if scope == "COMPETITION" else None,
        "country": target.competition_country if scope == "COUNTRY" else None,
    }
    return TeamAliasEntry(**(values | changes))


def index(
    *claims: TeamAliasEntry,
    names: dict[str, tuple[UUID, ...]] | None = None,
    countries: dict[UUID, frozenset[str]] | None = None,
) -> TeamIndex:
    grouped: dict[str, tuple[TeamAliasEntry, ...]] = {}
    for claim in claims:
        label = normalize_team_name(claim.name)
        grouped[label] = (*grouped.get(label, ()), claim)
    return TeamIndex(names, catalogued=names, countries=countries, claims=grouped)


AGF = fixture("AGF", "Brondby", competition="Superliga", country="Denmark")
DANISH = COUNTRIES | {"denmark", "norway", "scotland"}


def aarhus(
    source_code: str = "matchoutlook", competition: str = "Denmark Superliga"
) -> SourcePrediction:
    return source("Aarhus", "Brondby", competition=competition, source_code=source_code)


def resolve(
    prediction: SourcePrediction,
    target: CandidateFixture,
    *entries: TeamAliasEntry,
    known: TeamIndex | None = None,
) -> Decision:
    target = replace(target, home_aliases=entries)
    claims = index(*entries) if known is None else known
    return decide(prediction, [target], DANISH, known_teams=claims)


@pytest.mark.parametrize("scope", ["COMPETITION", "COUNTRY", "GLOBAL"])
def test_alias_resolves_in_its_scope_and_for_its_source_only(scope: str) -> None:
    entry = alias(AGF, "Aarhus", scope, provider_code="matchoutlook")
    matched = resolve(aarhus(), AGF, entry)
    assert (matched.classification, matched.fixture_id) == ("CONTEXTUAL_MATCH", AGF.fixture_id)
    assert (matched.candidates[0].home_alias_provenance or "").startswith(scope)
    for other in ("slybet", "predictz", "tips1960"):
        held = resolve(aarhus(other), AGF, entry)
        assert (held.classification, held.reason) == ("NEEDS_REVIEW", "OPPONENT_UNCONFIRMED")


@pytest.mark.parametrize(
    ("scope", "competition", "country"),
    [
        ("COMPETITION", "DBU Pokalen", "Denmark"),  # another competition of the country
        ("COUNTRY", "Superliga", "Norway"),  # the same name in another country
        ("COUNTRY", "UEFA Conference League", "Europe"),  # no association to agree with
        ("COUNTRY", "Superliga", ""),  # the fixture's own context is missing
        ("UNSCOPED", "Superliga", "Denmark"),
    ],
)
def test_alias_never_applies_outside_its_verified_context(
    scope: str, competition: str, country: str
) -> None:
    entry = alias(AGF, "Aarhus", scope)
    target = fixture("AGF", "Brondby", competition=competition, country=country)
    decision = resolve(aarhus(competition=""), target, entry)
    assert decision.classification != "CONTEXTUAL_MATCH"
    named = resolve(aarhus(competition=f"{country} {competition}".strip()), target, entry)
    assert named.classification != "CONTEXTUAL_MATCH"


def test_a_pick_without_context_uses_only_a_competition_alias() -> None:
    unnamed = aarhus(competition="")
    assert resolve(unnamed, AGF, alias(AGF, "Aarhus", "COMPETITION")).fixture_id == AGF.fixture_id
    for scope in ("COUNTRY", "GLOBAL"):
        assert resolve(unnamed, AGF, alias(AGF, "Aarhus", scope)).fixture_id is None


def test_a_competition_exception_overrides_the_country_alias() -> None:
    fremad = UUID(int=41)
    broad = alias(AGF, "Aarhus", "COUNTRY")
    exception = alias(AGF, "Aarhus", "COMPETITION", club=frozenset({fremad}))
    assert resolve(aarhus(), AGF, broad, known=index(broad, exception)).fixture_id is None
    elsewhere = replace(exception, competition_id=UUID(int=42))
    assert resolve(aarhus(), AGF, broad, known=index(broad, elsewhere)).fixture_id == AGF.fixture_id
    other_source = replace(exception, provider_code="predictz")
    assert (
        resolve(aarhus(), AGF, broad, known=index(broad, other_source)).fixture_id == AGF.fixture_id
    )


@pytest.mark.parametrize(
    ("scope", "namesake_country", "resolves"),
    [
        ("COUNTRY", "denmark", False),
        ("COUNTRY", "norway", True),
        ("COUNTRY", "world", False),  # an unknown country cannot rule the namesake out
        ("GLOBAL", "norway", False),
        ("COMPETITION", "denmark", True),
    ],
)
def test_an_unreviewed_namesake_blocks_a_broader_alias(
    scope: str, namesake_country: str, resolves: bool
) -> None:
    entry = alias(AGF, "Aarhus", scope)
    namesake = UUID(int=43)
    known = index(
        entry, names={"aarhus": (namesake,)}, countries={namesake: frozenset({namesake_country})}
    )
    assert (resolve(aarhus(), AGF, entry, known=known).fixture_id is not None) is resolves
    # A record reviewed as the same club is not a rival.
    reviewed = replace(entry, club=entry.club | {namesake})
    assert resolve(aarhus(), AGF, reviewed, known=known).fixture_id == AGF.fixture_id


def test_an_alias_shared_by_two_clubs_of_one_scope_stays_in_review() -> None:
    for scope in ("COMPETITION", "COUNTRY", "GLOBAL"):
        entry = alias(AGF, "Aarhus", scope)
        rival = replace(entry, club=frozenset({UUID(int=44)}))
        decision = resolve(aarhus(), AGF, entry, known=index(entry, rival))
        assert (decision.classification, decision.fixture_id) == ("NEEDS_REVIEW", None)


def test_an_alias_matches_its_full_name_only() -> None:
    entry = alias(AGF, "Aarhus", "COUNTRY")
    for printed in ("Aarhus Fremad", "Aarhus W", "Aarhus U19", "Aarhus II"):
        pick = source(
            printed, "Brondby", competition="Denmark Superliga", source_code="matchoutlook"
        )
        assert resolve(pick, AGF, entry).fixture_id is None


def test_an_alias_that_hides_the_team_category_must_record_it() -> None:
    reserve = fixture("AGF II", "Brondby", competition="Superliga", country="Denmark")
    entry = alias(reserve, "Aarhus", "COUNTRY")
    assert resolve(aarhus(), reserve, entry).fixture_id is None
    recorded = replace(entry, team_category="RESERVE")
    assert resolve(aarhus(), reserve, recorded).fixture_id == reserve.fixture_id


def test_rizespor_and_basaksehir_resolve_without_reaching_another_istanbul_club() -> None:
    countries = COUNTRIES | {"turkey"}
    target = fixture("Rizespor", "Başakşehir", competition="Süper Lig", country="Turkey")
    home = alias(target, "Caykur Rizespor", "COUNTRY")
    away = alias(target, "Istanbul Basaksehir", "COUNTRY", club=frozenset({target.away_team_id}))
    target = replace(target, home_aliases=(home,), away_aliases=(away,))
    pick = source(
        "Caykur Rizespor",
        "Istanbul Basaksehir",
        competition="Turkey Super Lig",
        source_code="predictz",
    )
    known = index(home, away)
    assert decide(pick, [target], countries, known_teams=known).fixture_id == target.fixture_id
    for other in ("Istanbulspor", "Istanbul", "Rizespor II"):
        for swapped in (replace(pick, home_team=other), replace(pick, away_team=other)):
            assert decide(swapped, [target], countries, known_teams=known).fixture_id is None


GERMAN = CompetitionAliasEntry("regional league north", None, "MULTILINGUAL:test")
NORD = {"competition": "Regionalliga Nord", "country": "Germany", "division": 4}


def test_a_verified_alias_names_the_competition() -> None:
    aliased = replace(fixture(**NORD), competition_aliases=(GERMAN,))  # type: ignore[arg-type]
    printed = source(competition="Germany Regional League North")
    decision = decide(printed, [aliased], COUNTRIES)
    (candidate,) = decision.evidence(printed)["candidates"]
    assert decision.fixture_id == aliased.fixture_id
    assert candidate["competition_relation"] == "MATCH"
    assert candidate["competition_alias_provenance"] == "MULTILINGUAL:test"
    assert "COMPETITION_CANONICAL_ALIAS" in candidate["supporting_evidence"]

    # Another source's private label, another country and another category say nothing.
    for entry, competition in (
        (replace(GERMAN, provider_code="predictz"), "Germany Regional League North"),
        (GERMAN, "Spain Regional League North"),
        (GERMAN, "Germany Regional League North Women"),
    ):
        refused = decide(
            source(competition=competition),
            [replace(aliased, competition_aliases=(entry,))],
            COUNTRIES,
        )
        assert all(item.competition_alias_provenance is None for item in refused.candidates)


def test_a_translated_name_is_tagged_but_is_not_a_match() -> None:
    target = fixture(**NORD)  # type: ignore[arg-type]
    decision = decide(source(competition="Germany Regional League North"), [target], COUNTRIES)
    (item,) = decision.candidates
    assert item.competition_translated and item.competition != "MATCH"
    assert "COMPETITION_TRANSLATED" in item.supporting_evidence()


def test_an_opponent_is_read_from_its_exact_team_day_and_competition() -> None:
    target = fixture("Ferencvarosi TC", "Chelsea")
    printed = source("Ferencvaros", "Chelsea")
    assert decide(printed, [target], COUNTRIES).fixture_id is None  # no team index, no reading
    decision = decide(printed, [target], COUNTRIES, known_teams={})
    (item,) = decision.candidates
    assert decision.fixture_id == target.fixture_id
    assert (item.home, item.home_alias_provenance) == ("VARIANT", "COMPETITION_DAY_OPPONENT")


@pytest.mark.parametrize(
    "case", ["known_club", "category", "dissimilar", "competition", "day", "provisional"]
)
def test_an_opponent_is_not_read_when_any_fact_is_missing(case: str) -> None:
    target = fixture("Ferencvarosi TC", "Chelsea")
    printed = source("Ferencvaros", "Chelsea")
    known: dict[str, tuple[UUID, ...]] = {}
    if case == "known_club":
        known = {"ferencvaros": (UUID(int=77),)}
    elif case == "category":
        printed = replace(printed, home_team="Ferencvaros U19")
    elif case == "dissimilar":
        printed = replace(printed, home_team="Honved")
    elif case == "competition":
        printed = replace(printed, competition="England FA Cup")
    elif case == "day":
        target = replace(target, kickoff_at=target.kickoff_at + timedelta(days=2))
    else:
        target = replace(target, identity_status="PROVISIONAL")
    decision = decide(printed, [target], COUNTRIES, known_teams=known)
    assert decision.classification != "CONTEXTUAL_MATCH"


def test_unique_strong_verified_beats_weak_rescheduled_or_adjacent_rival() -> None:
    verified = fixture(key="verified-same-day")
    rescheduled_provisional = fixture(
        key="provisional-rescheduled",
        identity="PROVISIONAL",
        kickoff=datetime(2026, 10, 3, 14, tzinfo=UTC),
        earlier=(datetime(2026, 10, 17, 14, tzinfo=UTC),),
    )
    decision = decide(source(), [verified, rescheduled_provisional], COUNTRIES)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.fixture_id == verified.fixture_id

    adjacent_weak = fixture(
        key="adjacent-weak",
        identity="PROVISIONAL",
        kickoff=datetime(2026, 10, 16, 14, tzinfo=UTC),
    )
    blank_comp = source(competition="")
    decision_blank = decide(blank_comp, [verified, adjacent_weak], COUNTRIES)
    assert (decision_blank.classification, decision_blank.reason) == (
        "CONTEXTUAL_MATCH",
        "UNIQUE_SAME_DAY",
    )
    assert decision_blank.fixture_id == verified.fixture_id


def test_verified_twin_resolves_with_blank_competition_or_international_regions() -> None:
    verified = fixture(key="verified-blank")
    provisional = fixture(key="provisional-blank", identity="PROVISIONAL")
    blank = decide(source(competition="N/A"), [provisional, verified], COUNTRIES)
    assert (blank.classification, blank.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_VERIFIED_TWIN")
    assert blank.fixture_id == verified.fixture_id

    countries = COUNTRIES | {"international", "asia"}
    asean_verified = fixture(
        "Ho Chi Minh",
        "Kuching FA",
        competition="ASEAN Club Championship",
        country="International",
        kind="CUP",
        key="asean-verified",
    )
    asean_prov = fixture(
        "Ho Chi Minh",
        "Kuching FA",
        competition="ASEAN Club Championship",
        country="Asia",
        kind="CUP",
        identity="PROVISIONAL",
        key="asean-prov",
    )
    asean_pick = source("Ho Chi Minh", "Kuching FA", competition="ASEAN Club Championship")
    asean = decide(asean_pick, [asean_prov, asean_verified], countries)
    assert (asean.classification, asean.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_VERIFIED_TWIN")
    assert asean.fixture_id == asean_verified.fixture_id


def test_singleton_and_twin_guardrails_reject_age_gender_and_competition_conflicts() -> None:
    verified = fixture(key="verified-senior")
    provisional = fixture(key="provisional-senior", identity="PROVISIONAL")
    # Two verified candidates never auto-resolve.
    second_verified = fixture(key="second-verified", identity="VERIFIED")
    assert decide(source(), [verified, second_verified], COUNTRIES).classification == "NEEDS_REVIEW"
    # Age-group and women's picks never match senior men's fixtures.
    assert (
        decide(source(home="Everton U21"), [provisional, verified], COUNTRIES).classification
        != "CONTEXTUAL_MATCH"
    )
    assert (
        decide(source(home="Everton Women"), [provisional, verified], COUNTRIES).classification
        != "CONTEXTUAL_MATCH"
    )
    # Competition conflict never resolves even with a verified twin.
    assert (
        decide(
            source(competition="Spain La Liga"), [provisional, verified], COUNTRIES
        ).classification
        != "CONTEXTUAL_MATCH"
    )


def test_confirmed_alias_seed_forwards_team_category() -> None:
    from unittest.mock import MagicMock

    from football.product.team_identity_aliases import (
        CURATED_CANONICAL_TEAM_ALIASES,
        seed_confirmed_canonical_aliases,
    )

    seeded_by_alias = {item.alias_name: item for item in CURATED_CANONICAL_TEAM_ALIASES}
    assert seeded_by_alias["Juventus II"].team_category == "U23"
    assert seeded_by_alias["Club NXT"].team_category == "RESERVE"
    assert seeded_by_alias["Muza"].team_category == "ACADEMY"

    cursor = MagicMock()
    canonical_id = UUID(int=42)
    comp_id = UUID(int=77)
    cursor.execute.return_value.fetchall.side_effect = [
        [{"lowered": "uefa europa conference league", "competition_id": str(comp_id)}],
        *[
            [{"canonical_team_id": str(canonical_id)}]
            for _ in CURATED_CANONICAL_TEAM_ALIASES
        ],
    ]
    cursor.execute.return_value.fetchone.side_effect = [
        {"team_id": str(canonical_id)},
        {"alias_id": str(UUID(int=99))},
    ] * len(CURATED_CANONICAL_TEAM_ALIASES)

    result = seed_confirmed_canonical_aliases(cursor, recorded_by="test-seed")
    assert result["registered"] == len(CURATED_CANONICAL_TEAM_ALIASES)
    assert result["skipped"] == 0


def test_egyptian_case_a_both_sides_aliased_and_hold_prevents_ping_pong() -> None:
    from football.product.external_prediction_association import contextual_refresh_hold
    from football.product.external_prediction_matching import POLICY_VERSION

    countries = COUNTRIES | {"egypt"}
    base = fixture(
        "Al Mokawloon Al Arab",
        "Modern Sport FC",
        competition="Premier League",
        country="Egypt",
        kind="LEAGUE",
        identity="VERIFIED",
    )
    target = replace(
        base,
        home_aliases=(
            TeamAliasEntry(
                name="El Mokawloon",
                alias_kind="TRANSLITERATION",
                provenance="Egypt Premier League",
                scope="COMPETITION",
                competition_id=base.competition_id,
            ),
        ),
        away_aliases=(
            TeamAliasEntry(
                name="Future FC",
                alias_kind="CLUB_RENAME",
                provenance="Future FC renamed Modern Sport FC",
                scope="COMPETITION",
                competition_id=base.competition_id,
            ),
        ),
    )
    pred = source(
        "El Mokawloon",
        "Future FC",
        competition="Egypt Premier League",
        source_code="soccervital",
    )
    decision = decide(pred, [target], countries)
    assert (decision.classification, decision.reason) == ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")
    assert decision.fixture_id == target.fixture_id

    # Auto-matched single recommendations at the current policy version are held so
    # background refresh cannot ping-pong them back into NEEDS_REVIEW.
    hold = contextual_refresh_hold(
        {"effective_match_status": "UNMATCHED", "conflicting": False, "finalized": False},
        {
            "basis": "POLICY",
            "reason": "AUTO_MATCHED_SINGLE_RECOMMENDATION",
            "policy_version": POLICY_VERSION,
            "classification": "CONTEXTUAL_MATCH",
        },
    )
    assert hold == "ALREADY_AUTO_MATCHED"


def test_supplied_european_vietnam_and_indonesia_aliases_resolve_correctly() -> None:
    from uuid import NAMESPACE_URL, uuid5

    pred_day = date(2026, 12, 17)
    uecl_id = uuid5(NAMESPACE_URL, "comp:uecl")
    vleague_id = uuid5(NAMESPACE_URL, "comp:vleague")
    liga1_id = uuid5(NAMESPACE_URL, "comp:liga1")
    countries = COUNTRIES | {
        "lithuania",
        "georgia",
        "finland",
        "vietnam",
        "indonesia",
        "andorra",
        "denmark",
        "germany",
        "czech-republic",
    }

    def team_uuid(name: str) -> UUID:
        return uuid5(NAMESPACE_URL, f"team:{name}")

    # 1. Inter Club d'Escaldes vs Aarhus (AGF)
    agf_id = team_uuid("Aarhus")
    agf_dup_id = team_uuid("AGF")
    escaldes_id = team_uuid("Inter Club d'Escaldes")
    f_escaldes = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:escaldes-agf"),
        kickoff_at=datetime(2026, 12, 17, 20, 0, tzinfo=UTC),
        home_names=("Inter Club d'Escaldes",),
        away_names=("Aarhus",),
        home_team_id=escaldes_id,
        away_team_id=agf_id,
        competition_id=uecl_id,
        competition_name="UEFA Europa Conference League",
        competition_country="Europe",
        competition_type="CUP",
        division=None,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:escaldes-agf"),
        home_aliases=(
            TeamAliasEntry(
                name="Inter Club D Escaldes",
                alias_kind="PROVIDER_LABEL",
                provenance="BTFStats",
                scope="COMPETITION",
                competition_id=uecl_id,
                club=frozenset({escaldes_id}),
            ),
            TeamAliasEntry(
                name="Inter Club dEscaldes",
                alias_kind="PROVIDER_LABEL",
                provenance="Statarea",
                scope="COMPETITION",
                competition_id=uecl_id,
                club=frozenset({escaldes_id}),
            ),
        ),
        away_aliases=(
            TeamAliasEntry(
                name="AGF",
                alias_kind="ABBREVIATION",
                provenance="AGF",
                scope="COMPETITION",
                competition_id=uecl_id,
                club=frozenset({agf_id, agf_dup_id}),
            ),
        ),
    )
    known = TeamIndex(
        {"agf": (agf_dup_id,), "aarhus": (agf_id,)},
        catalogued={"agf": (agf_dup_id,), "aarhus": (agf_id,)},
        countries={agf_id: frozenset({"denmark"}), agf_dup_id: frozenset({"denmark"})},
    )
    for home_txt, away_txt in (
        ("Inter Club D Escaldes", "Agf"),
        ("Inter Club d'Escaldes", "Aarhus"),
        ("Inter Club dEscaldes", "AGF"),
    ):
        dec = decide(
            source(
                home_txt,
                away_txt,
                prediction_date=pred_day,
                competition="UEFA Europa Conference League",
                source_code="btfstats",
            ),
            [f_escaldes],
            countries,
            known_teams=known,
        )
        assert dec.classification == "CONTEXTUAL_MATCH", (home_txt, away_txt, dec)
        assert dec.fixture_id == f_escaldes.fixture_id

    # 2. Kauno Žalgiris vs SC Freiburg (must not match FK Žalgiris Vilnius)
    kauno_id = team_uuid("Kauno Žalgiris")
    vilnius_id = team_uuid("FK Žalgiris Vilnius")
    freiburg_id = team_uuid("SC Freiburg")
    f_kauno = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:kauno-freiburg"),
        kickoff_at=datetime(2026, 12, 17, 20, 0, tzinfo=UTC),
        home_names=("Kauno Žalgiris",),
        away_names=("SC Freiburg",),
        home_team_id=kauno_id,
        away_team_id=freiburg_id,
        competition_id=uecl_id,
        competition_name="UEFA Europa Conference League",
        competition_country="Europe",
        competition_type="CUP",
        division=None,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:kauno-freiburg"),
        home_aliases=(
            TeamAliasEntry(
                name="FK Zalgiris Kaunas",
                alias_kind="PROVIDER_LABEL",
                provenance="Kauno",
                scope="COMPETITION",
                competition_id=uecl_id,
                club=frozenset({kauno_id}),
            ),
        ),
    )
    f_vilnius = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:vilnius-freiburg"),
        kickoff_at=datetime(2026, 12, 17, 20, 0, tzinfo=UTC),
        home_names=("FK Žalgiris Vilnius",),
        away_names=("SC Freiburg",),
        home_team_id=vilnius_id,
        away_team_id=freiburg_id,
        competition_id=uecl_id,
        competition_name="UEFA Europa Conference League",
        competition_country="Europe",
        competition_type="CUP",
        division=None,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:vilnius-freiburg"),
    )
    dec_kauno = decide(
        source(
            "FK Zalgiris Kaunas",
            "SC Freiburg",
            prediction_date=pred_day,
            competition="UEFA Conference League",
            source_code="statarea",
        ),
        [f_kauno, f_vilnius],
        countries,
        known_teams=known,
    )
    assert dec_kauno.classification == "CONTEXTUAL_MATCH"
    assert dec_kauno.fixture_id == f_kauno.fixture_id

    # 3. FK Jablonec vs FC Iberia 1999 (Saburtalo)
    jablonec_id = team_uuid("FK Jablonec")
    iberia_id = team_uuid("FC Iberia 1999")
    f_jablonec = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:jablonec-iberia"),
        kickoff_at=datetime(2026, 12, 17, 20, 0, tzinfo=UTC),
        home_names=("FK Jablonec",),
        away_names=("FC Iberia 1999",),
        home_team_id=jablonec_id,
        away_team_id=iberia_id,
        competition_id=uecl_id,
        competition_name="UEFA Europa Conference League",
        competition_country="Europe",
        competition_type="CUP",
        division=None,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:jablonec-iberia"),
        away_aliases=(
            TeamAliasEntry(
                name="Saburtalo",
                alias_kind="CLUB_RENAME",
                provenance="Saburtalo",
                scope="COMPETITION",
                competition_id=uecl_id,
                club=frozenset({iberia_id}),
            ),
        ),
    )
    dec_jablonec = decide(
        source(
            "Jablonec",
            "Saburtalo",
            prediction_date=pred_day,
            competition="UEFA Conference League",
            source_code="eaglepredict",
        ),
        [f_jablonec],
        countries,
        known_teams=known,
    )
    assert dec_jablonec.classification == "CONTEXTUAL_MATCH"
    assert dec_jablonec.fixture_id == f_jablonec.fixture_id

    # 4. FC Nordsjælland vs KuPS (Kuopio scoped to UECL, NOT global)
    nordsj_id = team_uuid("FC Nordsjælland")
    kups_id = team_uuid("KuPS")
    f_kups = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:nordsj-kups"),
        kickoff_at=datetime(2026, 12, 17, 20, 0, tzinfo=UTC),
        home_names=("FC Nordsjælland",),
        away_names=("KuPS",),
        home_team_id=nordsj_id,
        away_team_id=kups_id,
        competition_id=uecl_id,
        competition_name="UEFA Europa Conference League",
        competition_country="Europe",
        competition_type="CUP",
        division=None,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:nordsj-kups"),
        away_aliases=(
            TeamAliasEntry(
                name="Kuopio",
                alias_kind="ABBREVIATION",
                provenance="Kuopio",
                scope="COMPETITION",
                competition_id=uecl_id,
                club=frozenset({kups_id}),
            ),
        ),
    )
    dec_kups = decide(
        source(
            "Nordsjælland",
            "Kuopio",
            prediction_date=pred_day,
            competition="Europa Conference League",
            source_code="matchoutlook",
        ),
        [f_kups],
        countries,
        known_teams=known,
    )
    assert dec_kups.classification == "CONTEXTUAL_MATCH"
    assert dec_kups.fixture_id == f_kups.fixture_id

    # Country-scoped Kuopio alias must NOT match in an unrelated non-Finnish competition
    other_comp_id = uuid5(NAMESPACE_URL, "comp:friendly-intl")
    f_kups_country_only = replace(
        f_kups,
        competition_id=other_comp_id,
        competition_name="Club Friendly",
        away_aliases=(
            TeamAliasEntry(
                name="Kuopio",
                alias_kind="ABBREVIATION",
                provenance="Kuopio",
                scope="COUNTRY",
                country="Finland",
                club=frozenset({kups_id}),
            ),
        ),
    )
    dec_kups_other = decide(
        source(
            "Nordsjælland",
            "Kuopio",
            prediction_date=pred_day,
            competition="Club Friendly",
            source_code="matchoutlook",
        ),
        [f_kups_country_only],
        countries,
        known_teams=known,
    )
    assert dec_kups_other.classification != "CONTEXTUAL_MATCH"

    # 5. Thanh Hóa vs Hà Nội FC (Vietnam V.League 1)
    thanh_id = team_uuid("Thanh Hóa")
    hanoi_id = team_uuid("Ha Noi")
    hanoi_dup_id = team_uuid("Hanoi FC")
    f_vn = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:thanh-hanoi"),
        kickoff_at=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        home_names=("Thanh Hóa",),
        away_names=("Ha Noi",),
        home_team_id=thanh_id,
        away_team_id=hanoi_id,
        competition_id=vleague_id,
        competition_name="V.League 1",
        competition_country="Vietnam",
        competition_type="LEAGUE",
        division=1,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:thanh-hanoi"),
        home_aliases=(
            TeamAliasEntry(
                name="FLC Thanh Hoa",
                alias_kind="SPONSOR_NAME",
                provenance="FLC",
                scope="COUNTRY",
                country="Vietnam",
                club=frozenset({thanh_id}),
            ),
        ),
        away_aliases=(
            TeamAliasEntry(
                name="Hanoi FC",
                alias_kind="PROVIDER_LABEL",
                provenance="Hanoi FC",
                scope="COUNTRY",
                country="Vietnam",
                club=frozenset({hanoi_id, hanoi_dup_id}),
            ),
        ),
    )
    known_vn = TeamIndex(
        {"thanh hoa": (thanh_id,), "ha noi": (hanoi_id,), "hanoi fc": (hanoi_dup_id,)},
        catalogued={"thanh hoa": (thanh_id,), "ha noi": (hanoi_id,), "hanoi fc": (hanoi_dup_id,)},
        countries={
            thanh_id: frozenset({"vietnam"}),
            hanoi_id: frozenset({"vietnam"}),
            hanoi_dup_id: frozenset({"vietnam"}),
        },
    )
    for home_txt, away_txt in (("Thanh Hoa", "Hanoi FC"), ("FLC Thanh Hoa", "Ha Noi")):
        dec_vn = decide(
            source(
                home_txt,
                away_txt,
                prediction_date=pred_day,
                competition="Vietnam V.League 1",
                source_code="eaglepredict",
            ),
            [f_vn],
            countries,
            known_teams=known_vn,
        )
        assert dec_vn.classification == "CONTEXTUAL_MATCH", (home_txt, away_txt, dec_vn)
        assert dec_vn.fixture_id == f_vn.fixture_id

    # 6. Dewa United vs Isenmulang Kalteng (Adhyaksa rename in Indonesia Liga 1)
    dewa_id = team_uuid("Dewa United")
    isen_id = team_uuid("Isenmulang Kalteng")
    f_idn = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:dewa-isenmulang"),
        kickoff_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        home_names=("Dewa United",),
        away_names=("Isenmulang Kalteng",),
        home_team_id=dewa_id,
        away_team_id=isen_id,
        competition_id=liga1_id,
        competition_name="Liga 1",
        competition_country="Indonesia",
        competition_type="LEAGUE",
        division=1,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:dewa-isenmulang"),
        away_aliases=(
            TeamAliasEntry(
                name="Adhyaksa",
                alias_kind="CLUB_RENAME",
                provenance="Adhyaksa FC renamed Isenmulang Kalteng",
                scope="COUNTRY",
                country="Indonesia",
                club=frozenset({isen_id}),
            ),
        ),
    )
    dec_idn = decide(
        source(
            "Dewa United",
            "Adhyaksa",
            prediction_date=pred_day,
            competition="Indonesia Liga 1",
            source_code="eaglepredict",
        ),
        [f_idn],
        countries,
        known_teams=known_vn,
    )
    assert dec_idn.classification == "CONTEXTUAL_MATCH"
    assert dec_idn.fixture_id == f_idn.fixture_id

    # 7. The Vissai Ninh Binh must NOT auto-match Phu Dong (distinct legal sporting entities)
    hatinh_id = team_uuid("Hồng Lĩnh Hà Tĩnh")
    phudong_id = team_uuid("Phu Dong")
    f_phudong = CandidateFixture(
        fixture_id=uuid5(NAMESPACE_URL, "fix:hatinh-phudong"),
        kickoff_at=datetime(2026, 12, 17, 11, 0, tzinfo=UTC),
        home_names=("Hồng Lĩnh Hà Tĩnh",),
        away_names=("Phu Dong",),
        home_team_id=hatinh_id,
        away_team_id=phudong_id,
        competition_id=vleague_id,
        competition_name="V.League 1",
        competition_country="Vietnam",
        competition_type="LEAGUE",
        division=1,
        identity_status="VERIFIED",
        effective_fixture_id=uuid5(NAMESPACE_URL, "fix:hatinh-phudong"),
    )
    dec_vissai = decide(
        source(
            "Hong Linh Ha Tinh",
            "The Vissai Ninh Binh",
            prediction_date=pred_day,
            competition="VIETNAM - V-LEAGUE",
            source_code="statarea",
        ),
        [f_phudong],
        countries,
        known_teams=known_vn,
    )
    assert dec_vissai.classification != "CONTEXTUAL_MATCH"
