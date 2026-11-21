import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from scripts.official_source_catalog import load_catalog, main


@pytest.fixture
def catalog() -> dict[str, Any]:
    return {
        "reviewed_on": "2026-11-20",
        "sources": [
            {
                "publisher_code": "example_fa",
                "publisher_name": "Example Football Association",
                "region": "EUROPE",
                "country_code": "GB",
                "website": "https://example.org/",
                "scopes": [
                    {
                        "scope_code": "cup",
                        "name": "Example Cup",
                        "url": "https://example.org/cup",
                        "status": "INSPECTION_REQUIRED",
                        "reason_code": "EXTRACTION_NOT_VERIFIED",
                        "reason": "The fixtures page has not been tested for extraction.",
                        "evidence_urls": [],
                    }
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    ("field", "value", "expected_path"),
    [
        ("reason_code", " ", "reason_code"),
        ("status", "ACTIVE", "status"),
        ("status", "EXTRACTABLE", "evidence_urls"),
        ("url", "https://user:password@example.org/cup", "url"),
        ("url", "https:///no-host", "url"),
    ],
)
def test_invalid_dispositions_are_refused(
    tmp_path: Path, catalog: dict[str, Any], field: str, value: str, expected_path: str
) -> None:
    catalog["sources"][0]["scopes"][0][field] = value
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")

    with pytest.raises(ValueError, match=expected_path):
        load_catalog(path)


@pytest.mark.parametrize("duplicate", ["publisher", "scope"])
def test_duplicate_codes_are_refused(
    tmp_path: Path, catalog: dict[str, Any], duplicate: str
) -> None:
    sources = catalog["sources"]
    if duplicate == "publisher":
        sources.append({**sources[0], "publisher_name": "Other Name"})
    else:
        scopes = sources[0]["scopes"]
        scopes.append({**scopes[0], "name": "Other Competition"})
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")

    with pytest.raises(ValueError, match=f"Duplicate {duplicate} code"):
        load_catalog(path)


def test_duplicate_fields_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text('{"sources":[],"sources":[]}', encoding="utf-8")

    with pytest.raises(ValueError, match="Duplicate catalog field: sources"):
        load_catalog(path)


def test_cli_lists_scopes_for_a_publisher(
    tmp_path: Path, catalog: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    sources = catalog["sources"]
    sources.append({**sources[0], "publisher_code": "other_fa"})
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    expected = {**catalog, "sources": sources[:1]}

    assert main(["--catalog", str(path), "--publisher", "example_fa"]) == 0
    assert json.loads(capsys.readouterr().out) == expected


def test_shipped_catalog_accounts_for_initial_candidates() -> None:
    # Keep previously investigated candidates visible when canonical routes change.
    required_routes = {
        "aleagues.com.au",
        "allsvenskan.se",
        "anfp.cl",
        "apf.org.py",
        "auf.org.uy",
        "bundesliga.at",
        "bundesliga.com",
        "cafonline.com",
        "canpl.ca",
        "cbf.com.br",
        "concacaf.com/competitions/central-american-cup/matches",
        "concacaf.com/competitions/champions-cup/matches",
        "concacaf.com/competitions/gold-cup/matches",
        "concacaf.com/competitions/nations-league/matches",
        "concacaf.com/competitions/w-champions-cup/matches",
        "datencenter.dfb.de",
        "dimayor.com.co",
        "efl.com",
        "egyptianproleague.com",
        "ekstraklasa.org",
        "eliteserien.no",
        "eredivisie.nl",
        "figc.it",
        "fpf.org.pe",
        "frmf.ma",
        "ftf.org.tn",
        "fufa.co.ug",
        "ghanafa.org",
        "gol.conmebol.com",
        "hnl.hr",
        "indiansuperleague.com",
        "inside.fifa.com/data-centre/matches",
        "jleague.jp",
        "kleague.com",
        "laliga.com",
        "leagueofireland.ie",
        "legab.it",
        "legaseriea.it",
        "lfp.dz",
        "ligaindonesiabaru.com",
        "ligaportugal.pt",
        "ligaprofesional.ar",
        "ligue1.com",
        "lpf.ro",
        "mlssoccer.com",
        "npfl.com.ng",
        "nzfootball.co.nz",
        "oceaniafootball.com",
        "oceaniafootball.com/competitions",
        "portal.kleague.com",
        "premierleague.com",
        "proleague.be",
        "psl.co.za",
        "qsl.qa",
        "sfl.ch",
        "spfl.co.uk",
        "spl.com.sa",
        "spl.sg",
        "superliga.dk",
        "superliga.rs",
        "tff.org",
        "thaileague.co.th",
        "the-afc.com/en/livescores/afc_competitions.html",
        "the-aiff.com",
        "thecfa.cn",
        "thefa.com",
        "uaeproleague.ae",
        "uefa.com/european-qualifiers/fixtures-results",
        "uefa.com/uefachampionsleague/fixtures-results",
        "uefa.com/uefaconferenceleague/fixtures-results",
        "uefa.com/uefaeuropaleague/fixtures-results",
        "uefa.com/uefanationsleague",
        "uefa.com/uefayouthleague",
        "uefa.com/under21/fixtures-results",
        "uefa.com/womenschampionsleague",
        "uefa.com/womenseuropeanqualifiers/fixtures-results",
        "upl.ua",
        "uslchampionship.com",
        "veikkausliiga.com",
        "vpf.vn",
        "wslfootball.com",
    }

    registered_urls = set()
    for publisher in load_catalog()["sources"]:
        registered_urls.add(publisher["website"])
        registered_urls.update(publisher.get("candidate_urls", []))
        for scope in publisher["scopes"]:
            registered_urls.add(scope["url"])
            registered_urls.update(scope.get("candidate_urls", []))
    registered_routes = {
        url.netloc.lower().removeprefix("www.") + url.path.rstrip("/")
        for url in map(urlsplit, registered_urls)
    }

    assert required_routes <= registered_routes
