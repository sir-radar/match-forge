"""Publisher discovery: which Wikidata facts may nominate an official source.

Discovery nominates a competition's organizer as its official publisher. The parsers
decide which facts are trusted: only football competitions without a parent, only
organizers with a public HTTPS website, and only the names the evidence carries.
The database-backed nomination is covered by tests/integration/test_official_sources.py.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from football.product import official_source_discovery as discovery
from football.product import official_source_lookup as lookup


def binding(**values: str) -> dict[str, dict[str, str]]:
    return {key: {"value": value} for key, value in values.items()}


def sparql(*rows: dict[str, Any]) -> bytes:
    return json.dumps({"results": {"bindings": list(rows)}}).encode()


PREMIER = dict(
    comp="http://www.wikidata.org/entity/Q9448",
    compLabel="Premier League",
    org="http://www.wikidata.org/entity/Q19570",
    orgLabel="Premier League Ltd",
    orgSite="https://www.premierleague.com/",
    countryLabel="United Kingdom",
    countryCode="GB",
)


def test_query_service_rows_merge_names_and_drop_untrusted_publishers() -> None:
    found = discovery.parse_wikidata(
        sparql(
            binding(name="Premier League", compSite="http://insecure.example.org/", **PREMIER),
            binding(name="English Premier League", **PREMIER),
            # A label that is only an item id has no English name to match.
            binding(**{**PREMIER, "comp": "http://www.wikidata.org/entity/Q1", "compLabel": "Q1"}),
            # A publisher reachable only over HTTP, or on a private host, is never trusted.
            binding(**{**PREMIER, "comp": "x/Q2", "orgSite": "http://example.org/"}),
            binding(**{**PREMIER, "comp": "x/Q3", "orgSite": "https://league.local/"}),
            binding(compLabel="No item"),
        )
    )
    assert list(found) == ["Q9448"]
    league = found["Q9448"]
    assert league.names == {"premier league", "english premier league"}
    assert (league.organizer, league.organizer_site) == ("Q19570", "https://www.premierleague.com/")
    assert league.competition_site is None  # the HTTP competition site is dropped
    assert (league.country, league.country_code) == ("United Kingdom", "GB")


def claim(value: Any, rank: str = "normal") -> dict[str, Any]:
    wrapped = {"id": value} if isinstance(value, str) and value.startswith("Q") else value
    return {"rank": rank, "mainsnak": {"datavalue": {"value": wrapped}}}


def entity(label: str | None, aliases: tuple[str, ...] = (), **claims: list[Any]) -> dict[str, Any]:
    return {
        "labels": {"en": {"value": label}} if label else {},
        "aliases": {"en": [{"value": alias} for alias in aliases]},
        "claims": {prop: [claim(v) for v in values] for prop, values in claims.items()},
    }


LEAGUE = entity(
    "Ligue 1",
    ("French Ligue 1",),
    P641=[discovery.FOOTBALL],
    P664=["Q100", "Q101"],
    P17=["Q142"],
    P856=["https://www.ligue1.com/"],
)
RELATED = {
    "Q100": entity("No website"),
    "Q101": entity("Ligue de Football Professionnel", P856=["https://www.lfp.fr/"]),
    "Q142": entity("France", P297=["FR"]),
}


def fake_action_api(
    entities: dict[str, Any], related: dict[str, Any]
) -> tuple[Callable[[dict[str, str]], bytes], list[dict[str, str]]]:
    calls: list[dict[str, str]] = []

    def fetch(params: dict[str, str]) -> bytes:
        calls.append(params)
        if params["action"] == "wbsearchentities":
            hits = [
                {"id": "Q13394", "label": "Ligue 1"},
                {"id": "Q5", "label": "Ligue 2", "match": {"text": "ligue 1"}},
                {"id": "Q6", "label": "Something else"},
            ]
            return json.dumps({"search": hits}).encode()
        ids = params["ids"].split("|")
        pool = entities if "aliases" in params["props"] else related
        return json.dumps({"entities": {i: pool[i] for i in ids if i in pool}}).encode()

    return fetch, calls


def test_action_api_bundle_names_the_first_organizer_with_a_public_website() -> None:
    fetch, calls = fake_action_api(
        {"Q13394": LEAGUE, "Q5": entity("Ligue 2", P641=["Q5372"])}, RELATED
    )
    payload = discovery.action_bundle("Ligue 1", fetch, lambda request: request())
    # The search keeps exact label or matched-text hits; related ids come from the
    # football competition only (organizers and country), never the other sport's.
    assert calls[1]["ids"] == "Q13394|Q5"
    assert calls[2]["ids"] == "Q100|Q101|Q142"
    found = discovery.parse_action_bundle(payload)
    assert list(found) == ["Q13394"]
    league = found["Q13394"]
    assert (league.organizer, league.organizer_label) == ("Q101", "Ligue de Football Professionnel")
    assert league.organizer_site == "https://www.lfp.fr/"
    assert (league.country, league.country_code) == ("France", "FR")
    assert league.names == {"ligue 1", "french ligue 1"}
    assert league.competition_site == "https://www.ligue1.com/"
    assert discovery._parse(lookup.Evidence("p", lookup.ACTION_API, payload)) == found


@pytest.mark.parametrize(
    "competition",
    [
        entity("Ligue 1", P641=["Q5372"], P664=["Q101"]),  # another sport
        entity("Ligue 1", P641=[discovery.FOOTBALL], P664=["Q101"], P3450=["Q9"]),  # a sub-season
        entity("Other name", P641=[discovery.FOOTBALL], P664=["Q101"]),  # not the searched name
        entity(None, P641=[discovery.FOOTBALL], P664=["Q101"]),
        entity("Ligue 1", P641=[discovery.FOOTBALL], P664=["Q100"]),  # organizer without a site
    ],
)
def test_action_api_bundle_refuses_facts_that_cannot_name_a_publisher(
    competition: dict[str, Any],
) -> None:
    bundle = {
        "name": "Ligue 1",
        "entities": {"entities": {"Q13394": competition}},
        "related": {"entities": RELATED},
    }
    assert discovery.parse_action_bundle(json.dumps(bundle).encode()) == {}


def test_deprecated_claims_are_ignored() -> None:
    deprecated = {
        "claims": {"P664": [claim("Q1", rank="deprecated"), claim("Q2"), {"mainsnak": {}}]}
    }
    assert discovery._claims(deprecated, "P664") == ["Q2"]


@pytest.mark.parametrize(
    ("product", "wikidata", "matches"),
    [
        ("England", "United Kingdom", True),
        ("Scotland", "United Kingdom", True),
        ("France", "France", True),
        ("Côte d'Ivoire", "Cote d'Ivoire", True),
        ("England", "France", False),
        ("England", None, False),
    ],
)
def test_country_matching_accepts_home_nations_and_folded_names(
    product: str, wikidata: str | None, matches: bool
) -> None:
    candidate = discovery.WikidataCompetition(
        "Q1", "x", set(), wikidata, None, "Q2", "org", "https://example.org/", None
    )
    assert discovery._country_matches(product, candidate) is matches


def test_codes_are_slugs_or_stable_hashes() -> None:
    assert discovery._code("Ligue de Football Professionnel", "org") == (
        "ligue_de_football_professionnel"
    )
    hashed = discovery._code("1. Liga", "org")
    assert hashed.startswith("org_") and hashed == discovery._code("1. Liga", "org")
    assert len(discovery._code("a" * 80, "org")) == 48


def test_query_literals_escape_quotes_and_backslashes() -> None:
    query = discovery.wikidata_query(['Say "hi"', "back\\slash"])
    assert '"Say \\"hi\\""@en "back\\\\slash"@en' in query


def test_summary_reports_failure_only_when_nothing_was_answered() -> None:
    summary = discovery.DiscoverySummary(lookup_error="RATE_LIMITED: slow down")
    assert summary.as_dict()["status"] == "FAILED"
    summary.evidence.append("evidence/a.json")
    assert summary.as_dict()["status"] == "COMPLETED_WITH_ERRORS"
    assert summary.as_dict()["errors"] == {"wikidata": "RATE_LIMITED: slow down"}
    assert "status" not in discovery.DiscoverySummary().as_dict()
    summary.later(datetime(2026, 12, 9, tzinfo=UTC))
    summary.later(datetime(2026, 12, 8, tzinfo=UTC))
    assert summary.resume_at == "2026-12-08T00:00:00+00:00"
