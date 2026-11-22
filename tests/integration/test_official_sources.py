"""Official source registry: catalog seeding, inspection, acquisition and discovery."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import official_source_discovery as discovery
from football.product import official_sources as registry
from football.product.external_source_http import Page, SourceAccessError
from football.product.official_source_catalog import CATALOG_PATH
from psycopg.types.json import Jsonb

LEAGUE = UUID(int=9700)
CUP = UUID(int=9701)
SEASON = UUID(int=9710)
HOME, AWAY = UUID(int=9720), UUID(int=9721)
# Date-only rows: the CSV normalizer refuses local kickoff times for a division
# whose timezone is not verified.
CSV = (
    b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"
    b"X1,01/08/2030,Alpha,Beta,2,1\n"
    b"X1,08/08/2030,Beta,Alpha,0,0\n"
)


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn,
        conn.transaction(force_rollback=True),
    ):
        _seed(conn)
        yield conn


def _seed(conn: psycopg.Connection[Any]) -> None:
    for competition, name in ((LEAGUE, "Example Premier Division"), (CUP, "Example Cup")):
        conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
        conn.execute(
            """INSERT INTO football.product_competitions
               (competition_id,name,country,continent,competition_type,season_label,
                availability_status,source_roles,updated_at)
               VALUES (%s,%s,'Exampleland','Europe','LEAGUE','2030','NOT_ENOUGH_HISTORY','{}',
                       clock_timestamp())""",
            (competition, name),
        )
    conn.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, LEAGUE)
    )
    for team, name in ((HOME, "Alpha"), (AWAY, "Beta")):
        conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        conn.execute(
            "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
            "VALUES (%s,%s,'Exampleland',clock_timestamp())",
            (team, name),
        )
    for number, competition in enumerate((LEAGUE, LEAGUE, CUP)):
        fixture = UUID(int=9730 + number)
        conn.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, LEAGUE, SEASON),
        )
        conn.execute(
            """INSERT INTO football.product_fixtures
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,'2030-08-01T15:00Z','SCHEDULED','NOT_ENOUGH_HISTORY',
                       clock_timestamp())""",
            (fixture, competition, HOME, AWAY),
        )
    conn.execute(
        """INSERT INTO football.official_source_publishers
           (publisher_code,publisher_name,region,country_code,website,canonical_domain,origin)
           VALUES ('example_fa','Example FA','EUROPE','XE','https://example-fa.org/',
                   'example-fa.org','ADMIN')"""
    )
    conn.execute(
        """INSERT INTO football.official_source_scopes
           (publisher_code,scope_code,name,url,status,reason_code,reason,evidence_urls,origin,
            source_competition_code,score_basis)
           VALUES ('example_fa','premier','Example Premier Division',
                   'https://example-fa.org/results.csv','INSPECTION_REQUIRED','ADMIN_PROPOSAL',
                   'Proposed','{https://example-fa.org/about}','ADMIN','X1','REGULATION_90')"""
    )


def _reader(
    content_type: str = "text/csv", raw: bytes = CSV, error: SourceAccessError | None = None
) -> Callable[[str], Callable[[str], Page]]:
    def fetch(url: str) -> Page:
        if error is not None:
            raise error
        return Page(url, content_type, raw.decode(errors="replace"), len(raw), 1, raw)

    return lambda _base: fetch


def _scope(conn: psycopg.Connection[Any]) -> tuple[Any, ...]:
    row = conn.execute(
        """SELECT status, adapter, reason_code, inspection FROM football.official_source_scopes
           WHERE publisher_code='example_fa' AND scope_code='premier'"""
    ).fetchone()
    assert row is not None
    return tuple(row)


def _admit(conn: psycopg.Connection[Any], status: str = "ADMITTED") -> None:
    conn.execute(
        """UPDATE football.official_source_scopes
           SET competition_id=%s, adapter='FOOTBALL_DATA_CSV', status=%s, schedule_interval_hours=6
           WHERE publisher_code='example_fa' AND scope_code='premier'""",
        (LEAGUE, status),
    )


def test_catalog_reconcile_is_idempotent_and_keeps_admin_decisions(
    connection: psycopg.Connection[Any],
) -> None:
    first = registry.reconcile_catalog(connection)
    catalog = json.loads(CATALOG_PATH.read_text())
    scopes = sum(len(source["scopes"]) for source in catalog["sources"])
    assert first["publishers_added"] == len(catalog["sources"])
    assert first["scopes_added"] == scopes
    assert first["conflicts"] == []

    connection.execute(
        """UPDATE football.official_source_scopes SET status='REJECTED', revision=2
           WHERE publisher_code='fifa'"""
    )
    events = connection.execute("SELECT count(*) FROM football.official_source_events").fetchone()
    second = registry.reconcile_catalog(connection)
    assert (second["publishers_added"], second["scopes_added"], second["scopes_refreshed"]) == (
        0,
        0,
        0,
    )
    assert (
        connection.execute("SELECT count(*) FROM football.official_source_events").fetchone()
        == events
    )
    assert connection.execute(
        "SELECT DISTINCT status FROM football.official_source_scopes WHERE publisher_code='fifa'"
    ).fetchall() == [("REJECTED",)]


def test_inspection_classifies_format_mapping_and_access(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    result = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, _reader())
    status, adapter, reason, inspection = _scope(connection)
    assert (status, adapter, reason) == (
        "MAPPING_REQUIRED",
        "FOOTBALL_DATA_CSV",
        "COMPETITION_NOT_MAPPED",
    )
    assert result["status_after"] == "MAPPING_REQUIRED"
    assert (tmp_path / inspection["raw_path"]).read_bytes() == CSV

    connection.execute(
        "UPDATE football.official_source_scopes SET competition_id=%s WHERE scope_code='premier'",
        (LEAGUE,),
    )
    # Complete integrity evidence admits and schedules the scope without a click.
    admitted = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, _reader())
    assert admitted["status_after"] == "ENABLED"
    assert _scope(connection)[:3] == ("ENABLED", "FOOTBALL_DATA_CSV", "AUTO_ADMITTED")
    assert connection.execute(
        """SELECT schedule_interval_hours, (SELECT count(*) FROM football.official_source_events
             WHERE scope_code='premier' AND action='AUTO_ADMITTED')
           FROM football.official_source_scopes WHERE scope_code='premier'"""
    ).fetchone() == (registry.AUTO_SCHEDULE_HOURS, 1)
    connection.execute(
        """UPDATE football.official_source_scopes SET status='INSPECTION_REQUIRED',
             schedule_interval_hours=NULL WHERE scope_code='premier'"""
    )

    html = b"<html><table><tr><td>Alpha 2-1 Beta</td></tr></table></html>"
    registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, _reader("text/html", html)
    )
    status, _adapter, reason, inspection = _scope(connection)
    assert (status, reason) == ("ADAPTER_REQUIRED", "NO_SUPPORTED_ADAPTER")
    assert "register it in ADAPTERS" in inspection["development_task"]["body"]
    reason = connection.execute(
        "SELECT reason FROM football.official_source_scopes WHERE scope_code='premier'"
    ).fetchone()
    assert reason is not None and "official_sources.ADAPTERS" in reason[0]

    denied = SourceAccessError("AUTH_REQUIRED", "Source returned HTTP 401")
    registry.inspect_scope(connection, "example_fa", "premier", tmp_path, _reader(error=denied))
    assert _scope(connection)[:3][::2] == ("ACCESS_RESTRICTED", "AUTH_REQUIRED")


def test_admission_requires_evidence_adapter_mapping_and_score_basis(
    connection: psycopg.Connection[Any],
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            "UPDATE football.official_source_scopes SET status='ADMITTED' "
            "WHERE scope_code='premier'"
        )
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        _admit(connection)
        connection.execute(
            "UPDATE football.official_source_scopes "
            "SET status='ENABLED', schedule_interval_hours=NULL WHERE scope_code='premier'"
        )


def test_acquisition_is_gated_and_records_identical_bytes_once(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    blocked = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=False,
        reader=_reader(),
    )
    assert blocked["status"] == "FAILED" and "INSPECTION_REQUIRED" in blocked["issue"]

    _admit(connection)
    scheduled = registry.sync_scope(
        connection, "example_fa", "premier", tmp_path, run_id=None, scheduled=True, reader=_reader()
    )
    assert scheduled["status"] == "FAILED", "only ENABLED scopes run on schedule"

    matches = connection.execute("SELECT count(*) FROM football.matches").fetchone()
    first = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=False,
        reader=_reader(),
    )
    assert first["snapshot"] == "NEW"
    assert (first["fixtures"], first["results"]) == (2, 2)
    assert first["canonical_writes"]["status"] == "GATED"
    assert (tmp_path / first["raw_path"]).read_bytes() == CSV

    _admit(connection, "ENABLED")
    again = registry.sync_scope(
        connection, "example_fa", "premier", tmp_path, run_id=None, scheduled=True, reader=_reader()
    )
    assert again["snapshot"] == "UNCHANGED" and again["snapshot_id"] == first["snapshot_id"]
    assert connection.execute(
        "SELECT count(*) FROM football.official_source_snapshots"
    ).fetchone() == (1,)
    assert connection.execute("SELECT count(*) FROM football.matches").fetchone() == matches

    backfill = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=False,
        from_date=date(2030, 8, 5),
        to_date=date(2030, 8, 31),
        reader=_reader(),
    )
    assert (backfill["fixtures"], backfill["results"]) == (1, 1)


def _wikidata(*rows: dict[str, str]) -> bytes:
    rows = tuple(row | {"name": row["compLabel"]} for row in rows)
    return json.dumps(
        {"results": {"bindings": [{k: {"value": v} for k, v in row.items()} for row in rows]}}
    ).encode()


CUP_ROW = {
    "comp": "http://www.wikidata.org/entity/Q900001",
    "compLabel": "Example Cup",
    "countryLabel": "Exampleland",
    "countryCode": "XE",
    "org": "http://www.wikidata.org/entity/Q900002",
    "orgLabel": "Example Cup Organisers",
    "orgSite": "https://cup-organisers.example.com/",
}


def test_discovery_nominates_grounded_gaps_once(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    payload = _wikidata(
        CUP_ROW,
        # Covered by the admin scope already; no new candidate.
        CUP_ROW
        | {
            "comp": "http://www.wikidata.org/entity/Q900003",
            "compLabel": "Example Premier Division",
            "orgSite": "https://example-fa.org/",
        },
        # Same name in another country never matches.
        CUP_ROW | {"comp": "http://www.wikidata.org/entity/Q900004", "countryLabel": "Elsewhere"},
    )
    connection.execute(
        "UPDATE football.official_source_scopes SET competition_id=%s WHERE scope_code='premier'",
        (LEAGUE,),
    )
    summary = discovery.discover(connection, tmp_path, lambda _names: payload)
    assert summary["nominated"] == ["Q900001:Example Cup"]
    row = connection.execute(
        """SELECT p.origin, s.status, s.discovery->>'competition_id', s.evidence_urls
           FROM football.official_source_scopes s JOIN football.official_source_publishers p
             USING (publisher_code) WHERE s.discovery->>'wikidata_competition'='Q900001'"""
    ).fetchone()
    assert row is not None
    assert row[:3] == ("DISCOVERY", "DISCOVERED", str(CUP))
    assert "https://www.wikidata.org/wiki/Q900001" in row[3]
    assert [(tmp_path / path).read_bytes() for path in summary["evidence"]] == [payload]

    connection.execute(
        "UPDATE football.official_source_scopes SET status='REJECTED' "
        "WHERE discovery->>'wikidata_competition'='Q900001'"
    )
    again = discovery.discover(connection, tmp_path, lambda _names: payload)
    assert again["nominated"] == []
    assert connection.execute(
        "SELECT count(*) FROM football.official_source_scopes WHERE origin='DISCOVERY'"
    ).fetchone() == (1,)


def test_discovery_respects_candidate_limit(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection.execute("UPDATE football.official_source_settings SET discovery_max_candidates=1")
    payload = _wikidata(
        CUP_ROW,
        CUP_ROW
        | {
            "comp": "http://www.wikidata.org/entity/Q900005",
            "compLabel": "Example Premier Division",
            "orgSite": "https://premier.example.com/",
        },
    )
    summary = discovery.discover(connection, tmp_path, lambda _names: payload)
    assert len(summary["nominated"]) == 1 and summary["limit_reached"]


def test_discovery_keeps_partial_results_when_wikidata_refuses(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection.execute(
        "UPDATE football.official_source_scopes SET competition_id=%s WHERE scope_code='premier'",
        (LEAGUE,),
    )

    def refused(_names: list[str]) -> bytes:
        raise OSError("HTTP Error 429: rate limited")

    summary = discovery.discover(connection, tmp_path, refused)
    assert summary["status"] == "FAILED" and "429" in summary["issue"]
    assert summary["batches_skipped"] == 1 and summary["nominated"] == []

    calls: list[list[str]] = []

    def second_refused(names: list[str]) -> bytes:
        calls.append(names)
        if len(calls) > 1:
            raise OSError("HTTP Error 429: rate limited")
        return _wikidata(CUP_ROW)

    monkeypatch.setattr(discovery, "BATCH_SIZE", 1)
    connection.execute("UPDATE football.official_source_scopes SET competition_id=NULL")
    partial = discovery.discover(connection, tmp_path, second_refused)
    assert partial["status"] == "COMPLETED_WITH_ERRORS"
    assert partial["batches_skipped"] == 1


def test_inspection_tries_same_domain_evidence_when_the_resource_is_unreadable(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection.execute(
        """UPDATE football.official_source_scopes SET competition_id=%s,
             evidence_urls='{https://example-fa.org/about,https://other.example.com/x,
                             https://example-fa.org/results/2030.csv}'
           WHERE scope_code='premier'""",
        (LEAGUE,),
    )
    seen: list[str] = []

    def reader(_base: str) -> Callable[[str], Page]:
        def fetch(url: str) -> Page:
            seen.append(url)
            if url.endswith("/results.csv"):
                raise SourceAccessError("ACCESS_DENIED", "Source returned HTTP 403")
            if url.endswith("/about"):
                return Page(url, "text/html", "<p>About</p>", 12, 1, b"<p>About</p>")
            return Page(url, "text/csv", CSV.decode(), len(CSV), 1, CSV)

        return fetch

    summary = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, reader)
    # The first readable page is used; another domain is never tried.
    assert seen == ["https://example-fa.org/results.csv", "https://example-fa.org/about"]
    assert summary["reason_code"] == "NO_SUPPORTED_ADAPTER"
    attempts = _scope(connection)[3]["attempts"]
    assert [item["access"] for item in attempts] == ["ACCESS_DENIED", "OK"]


def test_discovered_scope_is_mapped_by_matching_teams_and_admitted(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    for number in range(2, 6):
        team = UUID(int=9722 + number)
        connection.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        connection.execute(
            "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
            "VALUES (%s,%s,'Exampleland',clock_timestamp())",
            (team, f"Team {number}"),
        )
        connection.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (UUID(int=9800 + number), LEAGUE, SEASON),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,'2030-08-01T15:00Z','SCHEDULED','NOT_ENOUGH_HISTORY',
                       clock_timestamp())""",
            (UUID(int=9800 + number), LEAGUE, team, HOME),
        )
    csv = b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n" + b"".join(
        f"X1,0{n}/08/2030,Team {n},Alpha,1,0\n".encode() for n in range(2, 6)
    )
    connection.execute(
        """UPDATE football.official_source_scopes SET score_basis=NULL, discovery=%s
           WHERE scope_code='premier'""",
        (Jsonb({"competition_id": str(LEAGUE)}),),
    )
    summary = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, _reader("text/csv", csv)
    )
    assert summary["status_after"] == "ENABLED"
    row = connection.execute(
        "SELECT competition_id, score_basis FROM football.official_source_scopes "
        "WHERE scope_code='premier'"
    ).fetchone()
    assert row == (LEAGUE, "REGULATION_90")

    # Names that are not the competition's teams leave the mapping to an Admin.
    connection.execute(
        """UPDATE football.official_source_scopes SET status='INSPECTION_REQUIRED',
             competition_id=NULL, schedule_interval_hours=NULL WHERE scope_code='premier'"""
    )
    stranger = CSV.replace(b"Alpha", b"Gamma").replace(b"Beta", b"Delta")
    summary = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, _reader("text/csv", stranger)
    )
    assert summary["status_after"] == "MAPPING_REQUIRED"


def test_robots_page_served_as_html_is_not_a_refusal() -> None:
    from football.product import external_source_http as http

    pages = {
        "/robots.txt": (200, "text/html", b"<html><title>Not found</title></html>"),
        "/files/a.pdf": (200, "application/pdf", b"%PDF-1.4"),
    }

    def request(url: Any, extra_types: frozenset[str] = frozenset()) -> tuple[int, str, str, bytes]:
        status, kind, body = pages[url.path]
        return status, "", kind, body

    original = http._request
    http._request = request  # type: ignore[assignment]
    try:
        page = http.SourceReader("https://example.org/", registry.READER_TYPES)(
            "https://example.org/files/a.pdf"
        )
    finally:
        http._request = original  # type: ignore[assignment]
    assert page.content_type == "application/pdf"
