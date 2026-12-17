import pytest
from football.contracts import CompetitionRulesError, CompetitionRulesV1


def test_competition_rules_distinguish_league_regulation_semantics() -> None:
    rules = _rules()

    assert rules.to_dict()["competition_format"] == "LEAGUE"
    assert rules.to_dict()["outcome_scope"] == "REGULATION_TIME"
    assert len(rules.sha256) == 64


def test_competition_rules_support_knockout_extra_time_and_shootout() -> None:
    rules = _rules(
        competition_format="KNOCKOUT",
        tie_structure="TWO_LEG",
        outcome_scope="INCLUDING_SHOOTOUT",
        extra_time_policy="POSSIBLE",
        shootout_policy="POSSIBLE",
        neutral_venue_policy="ALLOWED",
    )

    assert rules.tie_structure == "TWO_LEG"
    assert rules.shootout_policy == "POSSIBLE"


def test_competition_rules_reject_duplicate_sources_and_unknown_format() -> None:
    with pytest.raises(CompetitionRulesError, match="source references"):
        _rules(source_refs=("catalog", "catalog"))
    with pytest.raises(CompetitionRulesError, match="format"):
        _rules(competition_format="CUP")


def _rules(**overrides: object) -> CompetitionRulesV1:
    values: dict[str, object] = {
        "rules_id": "rules-epl-v1",
        "competition_ref": "competition-epl",
        "competition_format": "LEAGUE",
        "tie_structure": "ROUND_ROBIN",
        "outcome_scope": "REGULATION_TIME",
        "extra_time_policy": "NEVER",
        "shootout_policy": "NEVER",
        "neutral_venue_policy": "NOT_APPLICABLE",
        "policy_version": "competition-rules-v1",
        "source_refs": ("competition-catalog-v1",),
    }
    values.update(overrides)
    return CompetitionRulesV1(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "provider,raw_name,raw_country,exp_name,exp_country,exp_cont,exp_display",
    [
        (
            "soccerway",
            "ENGLAND: Championship",
            None,
            "Championship",
            "England",
            "Europe",
            "England — Championship",
        ),
        (
            "soccerway",
            "ENGLAND: Women’s FA Cup",
            None,
            "Women's FA Cup",
            "England",
            "Europe",
            "England — Women's FA Cup",
        ),
        ("soccerway", "SPAIN: LaLiga", None, "LaLiga", "Spain", "Europe", "Spain — LaLiga"),
        (
            "soccerway",
            "EUROPE: UEFA Champions League",
            "World",
            "UEFA Champions League",
            "Europe",
            "Europe",
            "Europe — UEFA Champions League",
        ),
        (
            "soccerway",
            "WORLD: FIFA World Cup",
            None,
            "FIFA World Cup",
            "International",
            "World",
            "International — FIFA World Cup",
        ),
        ("fotmob", "Serie A", "Italy", "Serie A", "Italy", "Europe", "Italy — Serie A"),
        (
            "api_football",
            "1. Liga",
            "Czech-Republic",
            "1. Liga",
            "Czech Republic",
            "Europe",
            "Czech Republic — 1. Liga",
        ),
        (
            "soccerway",
            "Playoffs: Final",
            "England",
            "Playoffs: Final",
            "England",
            "Europe",
            "England — Playoffs: Final",
        ),
    ],
)
def test_normalize_canonical_competition_contract(
    provider: str,
    raw_name: str,
    raw_country: str | None,
    exp_name: str,
    exp_country: str,
    exp_cont: str,
    exp_display: str,
) -> None:
    from football.product.competition_identity import normalize_canonical_competition

    norm = normalize_canonical_competition(provider, raw_name, raw_country)
    assert norm.name == exp_name
    assert norm.country == exp_country
    assert norm.continent == exp_cont
    assert norm.display_name == exp_display


def test_names_agree_isolates_confederations_and_categories() -> None:
    from football.product.competition_identity import competition_name_variants, names_agree

    uefa = competition_name_variants("UEFA Champions League", "")
    caf = competition_name_variants("CAF Champions League", "")
    women = competition_name_variants("Championship Women", "england")
    men = competition_name_variants("Championship", "england")
    assert not any(names_agree(a, b) for a in uefa for b in caf)
    assert not any(names_agree(a, b) for a in women for b in men)


def test_names_agree_drops_a_national_association_prefix_only_in_its_country() -> None:
    # Soccerway prints "FAW Welsh Cup" for API-Football's "Welsh Cup" (the 11 December
    # 2026 duplicate). The prefix is only an alias in its own country, and never leaves
    # a bare generic name that every cup there would agree with.
    from football.product.competition_identity import competition_name_variants, names_agree

    def agree(left: str, left_country: str, right: str, right_country: str) -> bool:
        return any(
            names_agree(a, b)
            for a in competition_name_variants(left, left_country)
            for b in competition_name_variants(right, right_country)
        )

    assert agree("FAW Welsh Cup", "wales", "Welsh Cup", "wales")
    assert not agree("FAW Welsh Cup", "wales", "Welsh Premier League", "wales")
    assert not agree("FAW Welsh Cup", "england", "Welsh Cup", "england")
    assert not agree("FAI Cup", "ireland", "League Cup", "ireland")
    assert not agree("FA Cup", "england", "League Cup", "england")


def test_competition_name_key_normalizes_number_words_and_redirect_phase_words() -> None:
    from football.product.competition_identity import competition_name_key
    from football.product.competition_redirects import _words

    assert competition_name_key("AFC Champions League Two") == competition_name_key(
        "AFC Champions League 2"
    )
    assert _words("CONCACAF Central American Cup - Play Offs", "North & Central America") == _words(
        "CONCACAF Central American Cup", "North & Central America"
    )
    assert _words("AFC Champions League Elite", "Asia") == _words(
        "AFC Champions League - League phase", "Asia"
    )


@pytest.mark.parametrize(
    ("raw", "exp_base", "exp_edition"),
    [
        ("Reykjavik Cup - 2027", "Reykjavik Cup", "2027"),
        ("Reykjavik Cup – 2027", "Reykjavik Cup", "2027"),
        ("Reykjavik Cup (2027)", "Reykjavik Cup", "2027"),
        ("Reykjavik Cup 2027", "Reykjavik Cup", "2027"),
        ("2027 Reykjavik Cup", "Reykjavik Cup", "2027"),
        ("Premier League 2026/27", "Premier League", "2026/2027"),
        ("Premier League 2026-2027", "Premier League", "2026/2027"),
        ("Reykjavik Cup 2027 - Group A", "Reykjavik Cup - Group A", "2027"),
        ("TSV 1860 Cup", "TSV 1860 Cup", None),
        ("1. Lig", "1. Lig", None),
        ("2. Bundesliga", "2. Bundesliga", None),
        ("Reykjavik Cup U19", "Reykjavik Cup U19", None),
        ("Reykjavik Cup Women - 2027", "Reykjavik Cup Women", "2027"),
    ],
)
def test_extract_competition_edition_handles_editions_and_preserves_markers(
    raw: str, exp_base: str, exp_edition: str | None
) -> None:
    from football.product.competition_identity import extract_competition_edition

    info = extract_competition_edition(raw)
    assert info.base_name == exp_base
    assert info.edition == exp_edition


def test_normalize_and_key_strip_year_edition_while_preserving_categories() -> None:
    from datetime import date

    from football.product.competition_identity import (
        competition_name_key,
        dynamic_edition_year,
        normalize_canonical_competition,
    )
    from football.product.external_match_context import competition_season

    norm = normalize_canonical_competition("api_football", "Reykjavik Cup - 2027", "Iceland")
    assert norm.name == "Reykjavik Cup"
    assert norm.country == "Iceland"
    assert norm.display_name == "Iceland — Reykjavik Cup"
    assert norm.edition == "2027"

    assert competition_name_key("Reykjavik Cup - 2027") == competition_name_key("Reykjavik Cup")
    assert competition_name_key("Reykjavik Cup - 2027") != competition_name_key(
        "Reykjavik Cup Women - 2027"
    )
    assert competition_name_key("Reykjavik Cup - 2027") != competition_name_key(
        "Reykjavik Cup U19 - 2027"
    )
    assert dynamic_edition_year(date(2027, 1, 15)) == 2027
    assert competition_season("Premier League 2026/27") == ("Premier League", (2026, 2027))
