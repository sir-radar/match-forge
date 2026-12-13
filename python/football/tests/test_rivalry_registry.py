import json
import re
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from football.rivalries.bindings import (
    Club,
    Team,
    club_country_keys,
    country_keys,
    match_teams,
)
from football.rivalries.discovery import parse_wikidata, slug
from football.rivalries.registry import (
    DEFAULT_REGISTRY_PATH,
    RegistryError,
    load_registry,
    normalized_aliases,
)

ARSENAL = Club("wikidata:Q9617", "England", frozenset({"arsenal"}))
SPURS = Club("wikidata:Q18741", "England", frozenset({"tottenham hotspur", "spurs"}))
ENUGU = Club("wikidata:Q1365", "Nigeria", frozenset({"enugu rangers", "rangers international"}))
GLASGOW = Club("wikidata:Q19448", "United-Kingdom", frozenset({"rangers"}))


def _registry() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(DEFAULT_REGISTRY_PATH.read_bytes())
    return document


def _write(tmp_path: Path, document: dict[str, Any]) -> Path:
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_seed_registry_is_valid_and_covers_required_regions() -> None:
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    clubs = {club["club_key"]: club for club in registry.clubs}
    verified = [item for item in registry.rivalries if item["review_status"] == "VERIFIED"]
    names = {item["name"] for item in verified}
    assert {
        "North London derby",
        "El Clásico",
        "Superclásico",
        "Old Firm",
        "Cairo derby",
        "Soweto derby",
        "Oriental derby",
        "Southwest derby",
        "Kariakoo derby",
    } <= names
    nigerian = {
        item["name"]
        for item in verified
        if all(clubs[key]["country"] == "Nigeria" for key in item["club_keys"])
    }
    assert {
        "Oriental derby",
        "Jos derby",
        "Southwest derby",
        "Northwest derby",
        "Niger Delta derby",
        "Zobia Super Classic",
    } <= nigerian
    for item in verified:
        assert any(ref["kind"] != "WIKIDATA" for ref in item["source_references"]), item
        assert "FRIENDLY" not in item["competition_scope"]


def test_registry_rejects_unknown_clubs_and_repeated_ids(tmp_path: Path) -> None:
    document = _registry()
    document["rivalries"][0]["club_keys"] = ["wikidata:Q1", "wikidata:Q2"]
    with pytest.raises(RegistryError, match="unknown clubs"):
        load_registry(_write(tmp_path, document))
    document = _registry()
    document["rivalries"][1]["rivalry_id"] = document["rivalries"][0]["rivalry_id"]
    with pytest.raises(RegistryError, match="repeats rivalry_id"):
        load_registry(_write(tmp_path, document))


def test_registry_schema_refuses_friendlies_and_bad_dates(tmp_path: Path) -> None:
    document = _registry()
    document["rivalries"][0]["competition_scope"] = ["LEAGUE", "FRIENDLY"]
    with pytest.raises(RegistryError, match="competition_scope"):
        load_registry(_write(tmp_path, document))
    document = _registry()
    document["rivalries"][0]["valid_to"] = document["rivalries"][0]["valid_from"]
    with pytest.raises(RegistryError, match="ends before it starts"):
        load_registry(_write(tmp_path, document))


def test_aliases_ignore_punctuation_and_club_suffixes() -> None:
    club = {"name": "Arsenal F.C.", "aliases": ["Arsenal F.C.", "Arsenal"]}
    assert normalized_aliases(club) == ["arsenal", "arsenal f c"]


def test_uk_nations_and_country_synonyms_corroborate() -> None:
    assert country_keys("England") & country_keys("United-Kingdom")
    assert country_keys("Scotland") & country_keys("United Kingdom")
    assert country_keys("USA") == country_keys("United States")
    assert not country_keys("World")
    assert not country_keys(None)
    assert not country_keys("Nigeria") & country_keys("Scotland")


def _team(number: int, names: set[str], countries: set[str], *, squad: bool = False) -> Team:
    return Team(UUID(int=number), names, countries, squad)


def test_match_teams_binds_every_identity_of_a_club() -> None:
    teams = [
        _team(1, {"arsenal"}, {"England"}),
        _team(2, {"arsenal"}, {"England", "World"}),  # second provider identity
        _team(3, {"tottenham hotspur"}, {"England"}),
    ]
    matches, ambiguous = match_teams([ARSENAL, SPURS], teams)
    assert {(m.team_id.int, m.club_key) for m in matches} == {
        (1, ARSENAL.club_key),
        (2, ARSENAL.club_key),
        (3, SPURS.club_key),
    }
    assert ambiguous == {}


def test_match_teams_needs_country_evidence_and_skips_squad_sides() -> None:
    teams = [
        _team(1, {"arsenal"}, {"Russia"}),  # same name, other country
        _team(2, {"arsenal"}, set()),  # no country evidence at all
        _team(3, {"arsenal"}, {"England"}, squad=True),  # Arsenal W
        _team(4, {"rangers"}, {"Nigeria"}),  # Glasgow Rangers alias, Nigerian team
    ]
    matches, ambiguous = match_teams([ARSENAL, GLASGOW, ENUGU], teams)
    assert matches == []
    assert ambiguous == {}


def test_clubs_in_a_neighbours_league_match_there_only() -> None:
    toronto = Club("wikidata:Q98", "Canada", frozenset({"toronto"}))
    teams = [_team(1, {"toronto"}, {"USA"}), _team(2, {"toronto"}, {"England"})]
    matches, _ = match_teams([toronto], teams)
    assert [match.team_id.int for match in matches] == [1]
    assert not club_country_keys("USA") & country_keys("Canada")  # one direction only


def test_registry_names_identify_one_club_per_country() -> None:
    """A common name shared by two clubs of one country would leave both unlinked."""
    owners: dict[tuple[str, str], set[str]] = {}
    for club in load_registry(DEFAULT_REGISTRY_PATH).clubs:
        for country in country_keys(club["country"]):
            for alias in normalized_aliases(club):
                owners.setdefault((country, alias), set()).add(club["club_key"])
    assert {key: clubs for key, clubs in owners.items() if len(clubs) > 1} == {}


def test_match_teams_reports_ambiguous_teams() -> None:
    twin = Club("wikidata:Q99", "England", frozenset({"arsenal"}))
    matches, ambiguous = match_teams([ARSENAL, twin], [_team(1, {"arsenal"}, {"England"})])
    assert matches == []
    assert ambiguous == {UUID(int=1): sorted([ARSENAL.club_key, twin.club_key])}


def _binding(rivalry: str, team: str, **extra: str) -> dict[str, Any]:
    row = {
        "r": {"value": f"http://www.wikidata.org/entity/{rivalry}"},
        "rLabel": {"value": "Test derby"},
        "t": {"value": f"http://www.wikidata.org/entity/{team}"},
        "tLabel": {"value": extra.pop("label", f"Club {team}")},
    }
    row.update({key: {"value": value} for key, value in extra.items()})
    return row


def test_parse_wikidata_keeps_two_club_items_only() -> None:
    rows = [
        _binding("Q10", "Q1", country="Nigeria", founded="1976-01-01T00:00:00Z"),
        _binding(
            "Q10",
            "Q2",
            country="Nigeria",
            founded="1990-05-01T00:00:00Z",
            article="https://en.wikipedia.org/wiki/Test_derby",
        ),
        _binding("Q11", "Q3", country="Spain"),  # one participant only
        _binding("Q12", "Q4", country="Spain"),
        _binding("Q12", "Q5", country="Spain", label="Spain women's national football team"),
    ]
    payload = json.dumps({"results": {"bindings": rows}}).encode()
    [candidate] = parse_wikidata(payload, date(2026, 11, 15))
    assert [club.club_key for club in candidate.clubs] == ["wikidata:Q1", "wikidata:Q2"]
    assert candidate.clubs[1].founded == "1990-05-01"
    assert [ref["kind"] for ref in candidate.references] == ["WIKIDATA", "WIKIPEDIA"]
    assert candidate.reason == "WIKIDATA_RIVALRY_ITEM"


def test_slug_is_ascii_and_bounded() -> None:
    assert slug("Derby de Lisboa – Clássico") == "derby-de-lisboa-classico"
    assert len(slug("x" * 400)) == 120


def test_forecasting_code_never_reads_the_rivalry_registry() -> None:
    """Rivalry flags are display-only: no modelling, feature or forecast module may see them."""
    source = Path(__file__).resolve().parents[1] / "src" / "football"
    allowed = {source / "rivalries", source / "product" / "cli.py"}
    offenders = [
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if not any(path == item or item in path.parents for item in allowed)
        and ("rivalr" in path.read_text(encoding="utf-8").lower())
    ]
    assert offenders == []
    migrations = Path(__file__).resolve().parents[3] / "infrastructure" / "migrations"
    for migration in sorted(migrations.glob("*.sql")):
        text = migration.read_text(encoding="utf-8")
        if "rivalry_definitions" in text:
            assert "rivalry" in migration.name, migration.name


def test_seed_labels_are_consistent() -> None:
    """Badge, type and scope agree; names are established names, not raw page titles."""
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    clubs = {club["club_key"]: club for club in registry.clubs}
    for item in registry.rivalries:
        first, second = (clubs[key]["country"] for key in item["club_keys"])
        same_country = bool(country_keys(first) & country_keys(second))
        assert (item["geographic_scope"] == "INTERNATIONAL") != same_country, item["rivalry_id"]
        local = {"SAME_CITY", "REGIONAL"} & set(item["rivalry_types"])
        assert (item["display_kind"] == "DERBY") == bool(local), item["rivalry_id"]
        assert not re.search(r"\b(F\.C|A\.F\.C|FC)\b|#", item["name"]), item["name"]
    names = {item["rivalry_id"]: item for item in registry.rivalries}
    assert names["liverpool-f-c-manchester-united-f-c-rivalry"]["name"] == "North West derby"
    assert names["derby-d-italia"]["display_kind"] == "RIVALRY"
    assert names["tynewear-derby"]["geographic_scope"] == "REGION"
    assert names["the-intercontinental-derby"]["rivalry_types"] == ["SAME_CITY"]
