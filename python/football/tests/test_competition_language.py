"""Competition names across languages: translation proposes, verified aliases decide."""

from uuid import UUID

import pytest
from football.product.competition_identity import (
    competition_alias_keys,
    competition_markers,
    strip_stage_suffix,
)
from football.product.competition_identity_aliases import (
    CURATED_COMPETITION_ALIASES,
    CompetitionAliases,
)
from football.product.competition_language import translated_names_agree


@pytest.mark.parametrize(
    ("country", "left", "right"),
    [
        ("germany", "Regionalliga Nord", "Regional League North"),
        ("germany", "Regionalliga Südwest", "Regionalliga Southwest"),
        ("germany", "Regionalliga Nordost", "Regionalliga North East"),
        ("austria", "Regionalliga Ost", "Regional League East"),
        ("spain", "Primera División", "First Division"),
        ("france", "Championnat National", "National Championship"),
        ("portugal", "Segunda Liga", "Second League"),
        ("sweden", "Ettan Södra", "Ettan South"),
        ("sweden", "Ettan Soedra", "Ettan South"),
        ("turkey", "Türkiye Kupası", "Turkiye Cup"),
        ("tanzania", "Ligi Kuu Bara", "Premier League Bara"),
        ("netherlands", "KNVB Beker", "KNVB Cup"),
    ],
)
def test_translated_names_agree(country: str, left: str, right: str) -> None:
    assert translated_names_agree(left, right, country)
    assert translated_names_agree(right, left, country)


@pytest.mark.parametrize(
    ("country", "left", "right"),
    [
        ("germany", "Regionalliga Nord", "Regional League South"),
        ("germany", "Regionalliga Nord", "Regional League Northeast"),
        ("germany", "Regionalliga Nord", "Regional League North Women"),
        ("germany", "Regionalliga Nord", "Regional League North U19"),
        ("spain", "Primera División", "Segunda División"),
        ("spain", "Primera División", "First Division Femenina"),
        ("portugal", "Taça da Liga", "Liga"),
        ("france", "Coupe Nationale", "National League"),
        # "Est" is east in France and nothing in Estonia.
        ("estonia", "Liga Est", "Liga East"),
    ],
)
def test_distinct_competitions_never_agree(country: str, left: str, right: str) -> None:
    assert not translated_names_agree(left, right, country)


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Serie A - Relegation Round", "Serie A"),
        ("K-League 1 Final Group A", "K-League 1"),
        ("Besta deildin - Championship Round", "Besta deildin"),
        ("Primera B Metropolitana Promotion Playoff", "Primera B Metropolitana"),
        # A qualification, a regional group and a competition's own words stay.
        ("World Cup Qualification", "World Cup Qualification"),
        ("Championship", "Championship"),
        ("Serie D Group A", "Serie D Group A"),
    ],
)
def test_stage_suffix(printed: str, name: str) -> None:
    assert strip_stage_suffix(printed) == name


def test_category_markers_in_other_languages() -> None:
    plain = competition_markers("Eredivisie")
    for name in ("Eredivisie Vrouwen", "Serie A Femminile", "Toppserien Kvinner", "Liga Sub-20"):
        assert competition_markers(name) != plain


def test_aliases_are_scoped_to_country_and_source() -> None:
    root, other = UUID(int=1), UUID(int=2)
    (key,) = competition_alias_keys("KPL", "kenya")
    aliases = CompetitionAliases({("kenya", key): {"": root, "predictz": other}})
    assert aliases.roots("KPL", "kenya") == {root}
    assert aliases.roots("K.P.L", "kenya", "soccerway") <= {root}
    assert aliases.roots("KPL", "kenya", "predictz") == {root, other}  # disagreement
    assert aliases.roots("KPL", "uganda") == set()
    assert aliases.names() == {root: {key}}


def test_curated_names_are_sourced_and_unique_within_a_country() -> None:
    seen: dict[tuple[str, str], int] = {}
    for index, item in enumerate(CURATED_COMPETITION_ALIASES):
        assert item.source.startswith("https://")
        for names in item.aliases.values():
            for name in names:
                for key in competition_alias_keys(name):
                    assert seen.setdefault((item.country, key), index) == index, name
