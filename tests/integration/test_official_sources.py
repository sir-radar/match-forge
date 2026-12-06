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
from football.product import official_source_lookup as lookup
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
    assert "official_sources.ADAPTERS" in inspection["development_task"]["body"]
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
    summary = discovery.discover(
        connection, tmp_path, lambda _names: payload, fetch_action=_no_action, clock=_Clock()
    )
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
    again = discovery.discover(
        connection, tmp_path, lambda _names: payload, fetch_action=_no_action, clock=_Clock()
    )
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
    summary = discovery.discover(
        connection, tmp_path, lambda _names: payload, fetch_action=_no_action, clock=_Clock()
    )
    assert len(summary["nominated"]) == 1 and summary["limit_reached"]


class _Clock(lookup.Clock):
    """No waiting: records sleeps and advances a fake monotonic clock."""

    def __init__(self) -> None:
        super().__init__()
        self.slept: list[float] = []
        self.elapsed = 0.0
        self.jitter = lambda: 0.0
        self.monotonic = lambda: self.elapsed
        self.sleep = self._sleep

    def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.elapsed += seconds


def _no_action(_params: dict[str, str]) -> bytes:
    raise AssertionError("the Action API must not be called")


def test_discovery_retries_then_defers_failed_names_without_hot_looping(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection.execute(
        "UPDATE football.official_source_scopes SET competition_id=%s WHERE scope_code='premier'",
        (LEAGUE,),
    )
    calls: list[str] = []

    def refused(names: list[str]) -> bytes:
        calls.append("sparql")
        raise OSError("connection reset")

    def action_refused(_params: dict[str, str]) -> bytes:
        calls.append("action")
        raise lookup.LookupRequestError(
            "RATE_LIMITED", "HTTP 429", http_status=429, retry_after=600
        )

    clock = _Clock()
    summary = discovery.discover(
        connection, tmp_path, refused, fetch_action=action_refused, clock=clock
    )
    assert summary["status"] == "FAILED" and "RATE_LIMITED" in summary["issue"]
    assert calls == ["sparql"] * lookup.MAX_ATTEMPTS + ["action"]
    assert len(clock.slept) == lookup.MAX_ATTEMPTS - 1
    assert summary["lookup"]["reasons"] == {"NETWORK_ERROR": 3, "RATE_LIMITED": 1}
    assert summary["resume_at"] is not None
    row = connection.execute(
        """SELECT status, attempts, reason_code, next_attempt_at > now() + interval '9 minutes'
           FROM football.official_source_discovery_lookups WHERE name_key='example cup'"""
    ).fetchone()
    assert row == ("FAILED", 1, "RATE_LIMITED", True)

    calls.clear()
    deferred = discovery.discover(
        connection, tmp_path, refused, fetch_action=action_refused, clock=_Clock()
    )
    assert calls == [] and deferred["lookup"]["deferred"] == 1
    assert deferred.get("status") != "FAILED"


def test_discovery_splits_timed_out_batches_and_honours_retry_after(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    def fetch(names: list[str]) -> bytes:
        calls.append(names)
        if len(names) > 1:
            raise lookup.LookupRequestError("QUERY_TIMEOUT", "HTTP 504", http_status=504)
        if names == ["Example Cup"] and calls.count(["Example Cup"]) == 1:
            raise lookup.LookupRequestError("RATE_LIMITED", "HTTP 429", retry_after=5)
        return _wikidata(CUP_ROW) if names == ["Example Cup"] else _wikidata()

    clock = _Clock()
    summary = discovery.discover(connection, tmp_path, fetch, fetch_action=_no_action, clock=clock)
    assert summary["nominated"] == ["Q900001:Example Cup"]
    assert clock.slept == [5.0]
    assert summary["lookup"]["batch_size_final"] == 1
    assert summary["status"] == "COMPLETED_WITH_ERRORS"
    keys = connection.execute(
        """SELECT name_key, status, evidence_form FROM football.official_source_discovery_lookups
           ORDER BY name_key"""
    ).fetchall()
    assert keys == [
        ("example cup", "FOUND", "WIKIDATA_SPARQL"),
        ("example premier division", "NO_MATCH", "WIKIDATA_SPARQL"),
    ]
    calls.clear()
    again = discovery.discover(connection, tmp_path, fetch, fetch_action=_no_action, clock=_Clock())
    # The nominated cup is no longer a gap; the remaining name is answered from cache.
    assert calls == [] and again["lookup"]["cache_hits"] == 1


def _entity(qid: str, label: str, claims: dict[str, list[Any]]) -> dict[str, Any]:
    def snak(value: Any) -> dict[str, Any]:
        data = {"id": value} if isinstance(value, str) and value.startswith("Q") else value
        return {"rank": "normal", "mainsnak": {"datavalue": {"value": data}}}

    return {
        "id": qid,
        "labels": {"en": {"value": label}},
        "claims": {prop: [snak(value) for value in values] for prop, values in claims.items()},
    }


def _action_api(params: dict[str, str]) -> bytes:
    if params["action"] == "wbsearchentities":
        hits = (
            [{"id": "Q900001", "label": "Example Cup"}] if params["search"] == "Example Cup" else []
        )
        return json.dumps({"search": hits}).encode()
    entities = {
        "Q900001": _entity(
            "Q900001", "Example Cup", {"P641": ["Q2736"], "P664": ["Q900002"], "P17": ["Q900009"]}
        ),
        "Q900002": _entity(
            "Q900002", "Example Cup Organisers", {"P856": ["https://cup-organisers.example.com/"]}
        ),
        "Q900009": _entity("Q900009", "Exampleland", {"P297": ["XE"]}),
    }
    return json.dumps(
        {"entities": {qid: entities[qid] for qid in params["ids"].split("|")}}
    ).encode()


def test_discovery_falls_back_to_the_action_api_and_resumes_from_its_evidence(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    def outage(_names: list[str]) -> bytes:
        raise lookup.LookupRequestError(
            "RATE_LIMITED", "HTTP 429", http_status=429, retry_after=3600
        )

    clock = _Clock()
    summary = discovery.discover(
        connection, tmp_path, outage, fetch_action=_action_api, clock=clock
    )
    assert summary["nominated"] == ["Q900001:Example Cup"]
    assert clock.slept == [], "a Retry-After beyond the cap stops the service instead of waiting"
    assert summary["lookup"]["stopped_reason"] == "SPARQL_RATE_LIMITED"
    assert summary["lookup"]["action_api_names"] == 2
    row = connection.execute(
        """SELECT s.evidence_urls, l.evidence_form, l.evidence_path
           FROM football.official_source_scopes s
           JOIN football.official_source_discovery_lookups l ON l.name_key='example cup'
           WHERE s.discovery->>'wikidata_competition'='Q900001'"""
    ).fetchone()
    assert row is not None and row[1] == "WIKIDATA_ACTION_API"
    assert "https://www.wikidata.org/wiki/Q900002" in row[0]
    assert json.loads((tmp_path / row[2]).read_bytes())["name"] == "Example Cup"

    def unused(_names: list[str]) -> bytes:
        raise AssertionError("cached names must not be queried")

    again = discovery.discover(
        connection, tmp_path, unused, fetch_action=_no_action, clock=_Clock()
    )
    assert again["lookup"]["cache_hits"] == 1 and again["nominated"] == []


def test_discovery_uses_the_one_admitted_publisher_of_a_country_when_wikidata_has_nothing(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _admit(connection)
    summary = discovery.discover(
        connection, tmp_path, lambda _names: _wikidata(), fetch_action=_no_action, clock=_Clock()
    )
    assert summary["nominated"] == ["example_fa:Example Cup"]
    assert summary["registry_nominated"] == 1
    row = connection.execute(
        """SELECT publisher_code, status, reason_code, discovery->>'admitted_scope'
           FROM football.official_source_scopes WHERE discovery->>'competition_id'=%s""",
        (str(CUP),),
    ).fetchone()
    assert row == ("example_fa", "DISCOVERED", "REGISTRY_COUNTRY_PUBLISHER", "example_fa/premier")
    again = discovery.discover(
        connection, tmp_path, lambda _names: _wikidata(), fetch_action=_no_action, clock=_Clock()
    )
    assert again["nominated"] == []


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
    # Every same-publisher candidate is read (another domain never is) and the one
    # that parses replaces the unreadable resource; the old URL stays in the history.
    assert seen == [
        "https://example-fa.org/results.csv",
        "https://example-fa.org/about",
        "https://example-fa.org/results/2030.csv",
        "https://example-fa.org/",
    ]
    assert summary["status_after"] == "ENABLED"
    assert summary["resource"] == "https://example-fa.org/results/2030.csv"
    attempts = _scope(connection)[3]["attempts"]
    assert [item["access"] for item in attempts] == ["ACCESS_DENIED", "OK", "OK", "OK"]
    assert connection.execute(
        """SELECT details->>'from', details->>'to' FROM football.official_source_events
           WHERE scope_code='premier' AND action='RESOURCE_SWITCHED'"""
    ).fetchall() == [
        ("https://example-fa.org/results.csv", "https://example-fa.org/results/2030.csv")
    ]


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


def test_admin_edits_survive_catalog_reconcile(connection: psycopg.Connection[Any]) -> None:
    registry.reconcile_catalog(connection)
    corrected = "https://bhutanfootball.org/bob-bhutan-womens-national-league/"
    # What an Admin edit writes: a new revision of the scope and a publisher edit event.
    connection.execute(
        """UPDATE football.official_source_scopes SET url=%s, revision=revision+1
           WHERE publisher_code='bhutan_ff' AND scope_code='womens_national_league'""",
        (corrected,),
    )
    connection.execute(
        """UPDATE football.official_source_publishers SET publisher_name='BFF (edited)'
           WHERE publisher_code='bhutan_ff'"""
    )
    connection.execute(
        """INSERT INTO football.official_source_events
           (publisher_code, scope_code, action, actor, reason)
           VALUES ('bhutan_ff', NULL, 'PUBLISHER_EDITED', 'OWNER', 'Admin edited the publisher')"""
    )
    # A changed seed catalog (or a restart) must not bring the old URL back.
    summary = registry.reconcile_catalog(connection)
    assert summary["scopes_refreshed"] == 0
    assert connection.execute(
        """SELECT s.url, p.publisher_name FROM football.official_source_scopes s
           JOIN football.official_source_publishers p USING (publisher_code)
           WHERE s.publisher_code='bhutan_ff' AND s.scope_code='womens_national_league'"""
    ).fetchone() == (corrected, "BFF (edited)")


STANDINGS_PAGE = (
    b"<html><body><a href='/category/womens-national-league/'>Womens National League</a>"
    b"<a href='/premier-league-results/'>Premier League results</a>"
    b"<table><tr><th>#</th><th>TEAMS</th><th>GP</th><th>W</th><th>D</th><th>L</th>"
    b"<th>PTS</th></tr><tr><td>1</td><td>Alpha WFC</td><td>9</td><td>9</td><td>0</td>"
    b"<td>0</td><td>27</td></tr></table></body></html>"
)


def test_inspection_follows_resource_roles_and_records_repair_guidance(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection.execute(
        """UPDATE football.official_source_scopes SET name='Example Women''s National League',
             gender='WOMEN', url='https://example-fa.org/wnl/',
             evidence_urls='{https://example-fa.org/wnl/,https://example-fa.org/news/,
                             https://example-fa.org/wnl-standings/}'
           WHERE scope_code='premier'"""
    )
    connection.execute(
        """INSERT INTO football.official_source_events
           (publisher_code, scope_code, action, actor, reason, details)
           VALUES ('example_fa','premier','SOURCE_REVISED','OWNER','Edited',%s)""",
        (
            Jsonb(
                {
                    "after": {
                        "resources": [
                            {"url": "https://example-fa.org/wnl/", "role": "MATCH_RESULTS"},
                            {"url": "https://example-fa.org/news/", "role": "ANNOUNCEMENT"},
                            {"url": "https://example-fa.org/wnl-standings/", "role": "ARCHIVE"},
                        ]
                    }
                }
            ),
        ),
    )
    seen: list[str] = []

    def reader(_base: str) -> Callable[[str], Page]:
        def fetch(url: str) -> Page:
            seen.append(url)
            if url.endswith("/wnl/"):
                raise SourceAccessError("ACCESS_DENIED", "Source returned HTTP 403")
            return Page(url, "text/html", "", len(STANDINGS_PAGE), 1, STANDINGS_PAGE)

        return fetch

    summary = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, reader)
    # Role order first; the announcement page is never tried as a feed.
    assert seen[:2] == ["https://example-fa.org/wnl/", "https://example-fa.org/wnl-standings/"]
    assert "https://example-fa.org/news/" not in seen
    assert summary["status_after"] == "ADAPTER_REQUIRED"
    inspection = _scope(connection)[3]
    assert inspection["resource_role"] == "ARCHIVE"
    assert [table["kind"] for table in inspection["tables"]] == ["STANDINGS"]
    # Only the women's page is suggested, never the men's results page.
    assert [item["url"] for item in inspection["link_candidates"]] == [
        "https://example-fa.org/category/womens-national-league/"
    ]
    task = inspection["development_task"]
    assert task["title"].startswith("Use a fixtures or results resource")
    assert "standings table" in task["body"] and "womens-national-league" in task["body"]
    assert "Next: use a fixtures or results resource" in summary["reason"]


def _add_league_teams(
    connection: psycopg.Connection[Any],
    name: str = "Team {n}",
    kickoff: str = "2030-08-01T15:00Z",
) -> None:
    """Four more LEAGUE teams, each with one home fixture against Alpha."""
    for number in range(2, 6):
        team = UUID(int=9722 + number)
        connection.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        connection.execute(
            "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
            "VALUES (%s,%s,'Exampleland',clock_timestamp())",
            (team, name.format(n=number)),
        )
        connection.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (UUID(int=9800 + number), LEAGUE, SEASON),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp())""",
            (UUID(int=9800 + number), LEAGUE, team, HOME, kickoff.format(n=number)),
        )


def test_a_parsing_resource_for_another_competition_is_not_admitted(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _add_league_teams(connection)
    connection.execute(
        "UPDATE football.official_source_scopes SET competition_id=%s WHERE scope_code='premier'",
        (LEAGUE,),
    )
    stranger = CSV.replace(b"Alpha", b"Gamma").replace(b"Beta", b"Delta")
    summary = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, _reader("text/csv", stranger)
    )
    assert (summary["status_after"], summary["reason_code"]) == (
        "MAPPING_REQUIRED",
        "COMPETITION_MISMATCH",
    )
    assert _scope(connection)[3]["mapped_team_match"]["matched"] == 0
    # The competition's own teams still admit it.
    teams = b"".join(f"X1,0{n}/08/2030,Team {n},Alpha,1,0\n".encode() for n in range(2, 6))
    own = b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n" + teams
    admitted = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, _reader("text/csv", own)
    )
    assert admitted["status_after"] == "ENABLED"


def test_acquisition_refuses_bytes_fetched_before_a_source_revision(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _admit(connection)

    def reader(_base: str) -> Callable[[str], Page]:
        def fetch(url: str) -> Page:
            # An edit lands while the old resource is being read.
            connection.execute(
                """UPDATE football.official_source_scopes SET url='https://example-fa.org/new.csv'
                   WHERE scope_code='premier'"""
            )
            return Page(url, "text/csv", CSV.decode(), len(CSV), 1, CSV)

        return fetch

    summary = registry.sync_scope(
        connection, "example_fa", "premier", tmp_path, run_id=None, scheduled=False, reader=reader
    )
    assert summary["status"] == "FAILED" and summary["issue"].startswith("SOURCE_REVISED")
    assert connection.execute(
        "SELECT count(*) FROM football.official_source_snapshots WHERE scope_code='premier'"
    ).fetchone() == (0,)


HOME_PAGE = b"""<html><title>Example FA</title>
<a href="/news/a-report">News</a><a href="/premier/fixtures-results">Fixtures and results</a>
<a href="/womens-premier/fixtures">Women's fixtures</a></html>"""
TABLE_PAGE = b"<html><title>Premier fixtures</title><table><tr><th>Date</th><th>Home</th>" + (
    b"<th>Away</th><th>Score</th></tr>"
    + b"".join(
        f"<tr><td>0{n}.09.2030</td><td>Team {n}</td><td>Alpha</td><td>{n}-0</td></tr>".encode()
        for n in range(2, 6)
    )
    + b"</table></html>"
)


def _site(pages: dict[str, bytes]) -> Callable[[str], Callable[[str], Page]]:
    def fetch(url: str) -> Page:
        if url not in pages:
            raise SourceAccessError("HTTP_ERROR", "Source returned HTTP 404")
        raw = pages[url]
        return Page(url, "text/html", raw.decode(), len(raw), 1, raw)

    return lambda _base: fetch


def test_home_page_scope_is_repaired_mapped_and_admitted_without_an_admin(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _add_league_teams(connection, "FC Team {n}", "2030-09-0{n}T15:00Z")
    connection.execute(
        """UPDATE football.official_source_scopes SET url='https://example-fa.org/',
             evidence_urls='{}' WHERE scope_code='premier'"""
    )
    site = _site(
        {
            "https://example-fa.org/": HOME_PAGE,
            "https://example-fa.org/premier/fixtures-results": TABLE_PAGE,
            "https://example-fa.org/womens-premier/fixtures": TABLE_PAGE,
        }
    )
    summary = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, site)
    assert summary["status_after"] == "ENABLED"
    row = connection.execute(
        """SELECT url, competition_id, extraction->'columns', revision, schedule_interval_hours
           FROM football.official_source_scopes WHERE scope_code='premier'"""
    ).fetchone()
    assert row == (
        "https://example-fa.org/premier/fixtures-results",
        LEAGUE,
        {"date": "Date", "home": "Home", "away": "Away", "score": "Score"},
        5,
        registry.AUTO_SCHEDULE_HOURS,
    )
    actions = [
        action
        for (action,) in connection.execute(
            """SELECT action FROM football.official_source_events WHERE scope_code='premier'
               ORDER BY event_id"""
        )
    ]
    assert actions == [
        "AUTO_MAPPED",
        "RESOURCE_SWITCHED",
        "EXTRACTION_INFERRED",
        "INSPECTED",
        "AUTO_ADMITTED",
    ]
    attempts = _scope(connection)[3]["attempts"]
    # The women's link is never followed for this men's scope, and news is not read.
    assert [item["url"] for item in attempts] == [
        "https://example-fa.org/",
        "https://example-fa.org/premier/fixtures-results",
    ]


def test_fixture_identity_never_maps_across_gender(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _add_league_teams(connection, "FC Team {n}", "2030-09-0{n}T15:00Z")
    connection.execute(
        """UPDATE football.official_source_scopes SET url='https://example-fa.org/table',
             gender='WOMEN', name='Example Women''s Premier' WHERE scope_code='premier'"""
    )
    site = _site({"https://example-fa.org/table": TABLE_PAGE})
    summary = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, site)
    assert summary["status_after"] == "MAPPING_REQUIRED"
    match = _scope(connection)[3]["competition_match"]
    assert match["outcome"] == "NO_MATCHING_COMPETITION"
    assert match["rejected"][0]["competition"] == "Example Premier Division"


def test_unchanged_failures_back_off_instead_of_retrying_the_same_configuration(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    denied = SourceAccessError("ACCESS_DENIED", "Source returned HTTP 403")
    for _attempt in range(2):
        registry.inspect_scope(connection, "example_fa", "premier", tmp_path, _reader(error=denied))
    inspection = _scope(connection)[3]
    assert inspection["failures"] == 2
    assert inspection["outcome"] == ["ACCESS_RESTRICTED", "ACCESS_DENIED"]
    assert inspection["next_attempt_at"] > inspection["checked_at"]


SHELL_HOME = b'<html><title>Example FA</title><a href="/premier/fixtures">Fixtures</a></html>'
SHELL_PAGE = b"<html><title>Premier fixtures</title><div id='app'></div></html>"
API = "https://api.example-data.com/v1/matches"
TODAY_API = API + "?from=2026-11-22&to=2026-11-22&pageSize=20"


def _api_matches(numbers: range) -> bytes:
    return json.dumps(
        {
            "matches": [
                {
                    "id": n,
                    "kickoff": f"2030-09-0{n}T15:00:00Z",
                    "homeTeam": {"name": f"Team {n}"},
                    "awayTeam": {"name": "Alpha"},
                    "status": "FINISHED",
                    "score": {"fullTime": {"home": n, "away": 0}},
                }
                for n in numbers
            ]
        }
    ).encode()


def _client_rendered_site(api_status: int | None) -> Callable[[str], Callable[[str], Page]]:
    """The publisher pages are an empty shell; the API answers directly unless api_status."""

    def fetch(url: str) -> Page:
        pages = {
            "https://example-fa.org/": SHELL_HOME,
            "https://example-fa.org/premier/fixtures": SHELL_PAGE,
        }
        if url in pages:
            return Page(url, "text/html", "", len(pages[url]), 1, pages[url])
        if url.startswith(API) and api_status is None:
            # The captured call covers one day; the widened season window covers four matches.
            raw = _api_matches(range(2, 3) if url == TODAY_API else range(2, 6))
            return Page(url, "application/json", "", len(raw), 1, raw)
        raise SourceAccessError("ACCESS_DENIED", f"Source returned HTTP {api_status or 404}")

    return lambda _base: fetch


def _browser(method: str = "GET", requests_api: bool = True) -> Any:
    from football.product.official_source_browser import Document

    def render(url: str) -> list[Document]:
        documents = [Document(url, "RENDER", "text/html", SHELL_PAGE)]
        if requests_api and url.endswith("/premier/fixtures"):
            raw = _api_matches(range(2, 6))
            documents.insert(0, Document(TODAY_API, method, "application/json", raw))
        return documents

    return render


def _shell_scope(connection: psycopg.Connection[Any]) -> None:
    _add_league_teams(connection, "FC Team {n}", "2030-09-0{n}T15:00Z")
    connection.execute(
        """UPDATE football.official_source_scopes SET url='https://example-fa.org/',
             evidence_urls='{}' WHERE scope_code='premier'"""
    )


def test_a_client_rendered_page_is_repaired_to_its_api_over_a_season_window(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _shell_scope(connection)
    summary = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, _client_rendered_site(None), _browser()
    )
    assert summary["status_after"] == "ENABLED"
    row = connection.execute(
        """SELECT url, acquisition_method, evidence_urls, competition_id
           FROM football.official_source_scopes WHERE scope_code='premier'"""
    ).fetchone()
    assert row is not None
    url, method, evidence, competition = row
    # Read directly (no browser), over the widened window, with the calling page as provenance.
    assert url.startswith(API + "?from=") and url != TODAY_API
    assert (method, competition) == (None, LEAGUE)
    assert evidence == ["https://example-fa.org/premier/fixtures", url]
    replayed = [item for item in _scope(connection)[3]["attempts"] if item.get("via") == "API"]
    assert replayed and replayed[0]["fixtures"] == 4


def test_an_api_that_cannot_be_replayed_is_acquired_by_rendering(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _shell_scope(connection)
    site, browser = _client_rendered_site(403), _browser("POST")
    summary = registry.inspect_scope(connection, "example_fa", "premier", tmp_path, site, browser)
    assert summary["status_after"] == "ENABLED"
    status, _adapter, _reason, inspection = _scope(connection)
    assert inspection["browser_page"] == "https://example-fa.org/premier/fixtures"
    assert connection.execute(
        """SELECT url, acquisition_method FROM football.official_source_scopes
           WHERE scope_code='premier'"""
    ).fetchone() == (TODAY_API, "BROWSER")
    acquired = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=True,
        reader=site,
        browser=browser,
    )
    assert (acquired["snapshot"], acquired["fixtures"], acquired["results"]) == ("NEW", 4, 4)
    # A page that stops calling the API fails the run visibly instead of storing something else.
    missing = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=True,
        reader=site,
        browser=_browser("POST", requests_api=False),
    )
    assert missing["status"] == "FAILED" and missing["issue"].startswith("BROWSER_RESOURCE_MISSING")


def _paged_api(matches: list[date]) -> tuple[Callable[[str], Callable[[str], Page]], list[str]]:
    """A date-windowed API that answers at most ``pageSize`` matches, earliest first."""
    from urllib.parse import parse_qs, urlsplit

    requested: list[str] = []

    def fetch(url: str) -> Page:
        requested.append(url)
        query = parse_qs(urlsplit(url).query)
        first, last = date.fromisoformat(query["from"][0]), date.fromisoformat(query["to"][0])
        size = int(query["pageSize"][0])
        days = [day for day in matches if first <= day <= last][:size]
        raw = json.dumps(
            {
                "matches": [
                    {
                        "id": day.toordinal(),
                        "kickoff": f"{day.isoformat()}T15:00:00Z",
                        "homeTeam": {"name": f"Home {day.toordinal()}"},
                        "awayTeam": {"name": "Alpha"},
                        "status": "FINISHED",
                        "score": {"fullTime": {"home": 1, "away": 0}},
                    }
                    for day in days
                ]
            }
        ).encode()
        return Page(url, "application/json", "", len(raw), 1, raw)

    return (lambda _base: fetch), requested


def _windowed_scope(connection: psycopg.Connection[Any], first: date, last: date) -> None:
    connection.execute(
        """UPDATE football.official_source_scopes
           SET url=%s, adapter='STRUCTURED_MATCH_DATA', competition_id=%s, status='ENABLED',
               schedule_interval_hours=24
           WHERE scope_code='premier'""",
        (f"{API}?from={first}&to={last}&pageSize=4", LEAGUE),
    )


def test_a_windowed_api_is_read_in_windows_that_never_fill_a_page(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from datetime import timedelta

    today = date.today()
    matches = [today - timedelta(days=40) + timedelta(days=5 * n) for n in range(17)]
    reader, requested = _paged_api(matches)
    _windowed_scope(connection, today - timedelta(days=40), today + timedelta(days=39))
    summary = registry.sync_scope(
        connection, "example_fa", "premier", tmp_path, run_id=None, scheduled=True, reader=reader
    )
    begin = today - timedelta(days=39)
    expected = [day for day in matches if begin <= day <= begin + timedelta(days=79)]
    # The single 80-day call would have answered 4 of them; windows that fill the page
    # are halved and read again, so every match is stored and reconciled exactly once.
    assert summary["fixtures"] == len(expected) and summary["results"] == len(expected)
    windows = summary["windows"]
    assert windows and all(item["fixtures"] < 4 for item in windows if "snapshot_id" in item)
    assert all("official_results" in item for item in windows if "snapshot_id" in item)
    assert len(requested) > len(windows)  # truncated answers were read, not stored
    stored = connection.execute(
        "SELECT sum(fixtures) FROM football.official_source_snapshots WHERE scope_code='premier'"
    ).fetchone()
    assert stored == (len(expected),)
    decided = connection.execute(
        "SELECT count(DISTINCT snapshot_id) FROM football.official_result_decisions "
        "WHERE scope_code='premier'"
    ).fetchone()
    assert decided == (len([item for item in windows if "snapshot_id" in item]),)


def test_history_windows_skip_an_off_season_and_repeat_as_replays(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from datetime import timedelta

    from football.product import historical_recovery

    today = date.today()
    # A season that ended 200 days ago; the current window is empty.
    matches = [today - timedelta(days=260) + timedelta(days=7 * n) for n in range(8)]
    reader, _requested = _paged_api(matches)
    _windowed_scope(connection, today - timedelta(days=7), today + timedelta(days=7))
    planned = historical_recovery.official_history_windows(
        connection, tmp_path, execute=False, today=today
    )
    assert planned["scopes"] == 1
    first = historical_recovery.official_history_windows(
        connection, tmp_path, execute=True, today=today, reader=reader
    )
    result = first["results"]["example_fa/premier"]
    assert result["fixtures"] == len(matches) and result["new_snapshots"] == result["stored"]
    events = connection.execute(
        "SELECT count(*) FROM football.official_source_events "
        "WHERE scope_code='premier' AND action='ACQUISITION_FAILED'"
    ).fetchone()
    assert events == (0,)
    again = historical_recovery.official_history_windows(
        connection, tmp_path, execute=True, today=today, reader=reader
    )
    assert again["results"]["example_fa/premier"]["new_snapshots"] == 0
    replay = connection.execute(
        "SELECT count(*) FROM football.official_result_decisions WHERE scope_code='premier'"
    ).fetchone()
    assert replay == (len(matches),)


def _copy_scope(connection: psycopg.Connection[Any], code: str, name: str) -> None:
    connection.execute(
        """INSERT INTO football.official_source_scopes
           (publisher_code,scope_code,name,url,status,reason_code,reason,evidence_urls,origin,
            adapter,source_competition_code,score_basis,competition_id,schedule_interval_hours)
           SELECT publisher_code,%s,%s,url,status,reason_code,reason,evidence_urls,origin,
                  adapter,source_competition_code,score_basis,competition_id,
                  schedule_interval_hours
             FROM football.official_source_scopes WHERE scope_code='premier'""",
        (code, name),
    )


def test_a_scope_repeating_an_earlier_scopes_feed_is_returned_to_mapping(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from datetime import timedelta

    today = date.today()
    reader, _requested = _paged_api([today - timedelta(days=2)])
    _windowed_scope(connection, today - timedelta(days=7), today + timedelta(days=7))
    for code, minutes in (("premier", 10), ("cup", 1)):
        if code == "cup":
            # The cup page linked the league's feed, so its fixtures identified the league.
            _copy_scope(connection, "cup", "Example Cup")
        connection.execute(
            """INSERT INTO football.official_source_events
               (publisher_code,scope_code,action,from_status,to_status,actor,reason,recorded_at)
               VALUES ('example_fa',%s,'AUTO_ADMITTED','EXTRACTABLE','ENABLED','system:test',
                       'Admitted', clock_timestamp() - make_interval(mins => %s))""",
            (code, minutes),
        )
    league = registry.sync_scope(
        connection, "example_fa", "premier", tmp_path, run_id=None, scheduled=True, reader=reader
    )
    assert league.get("status") != "FAILED" and league["fixtures"] == 1
    cup = registry.sync_scope(
        connection, "example_fa", "cup", tmp_path, run_id=None, scheduled=True, reader=reader
    )
    assert cup["status"] == "FAILED" and cup["issue"].startswith("DUPLICATE_RESOURCE")
    rows = connection.execute(
        """SELECT scope_code, status, reason_code FROM football.official_source_scopes
           WHERE publisher_code='example_fa' ORDER BY 1"""
    ).fetchall()
    assert rows == [
        ("cup", "MAPPING_REQUIRED", "DUPLICATE_RESOURCE"),
        ("premier", "ENABLED", "ADMIN_PROPOSAL"),
    ]
    assert connection.execute(
        "SELECT count(*) FROM football.official_source_snapshots WHERE scope_code='cup'"
    ).fetchone() == (0,)


def test_earlier_seasons_are_read_newest_first_and_settled_ones_are_not_read_again(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product import historical_recovery

    served = {"2024-25": date(2025, 3, 1), "2023-24": date(2024, 3, 1)}
    requested: list[str] = []

    def fetch(url: str) -> Page:
        requested.append(url)
        start = next((day for season, day in served.items() if f"/{season}/" in url), None)
        weeks = range(4) if start is not None else range(0)
        days = [date.fromordinal(start.toordinal() + 7 * n) for n in weeks if start]
        raw = json.dumps(
            {
                "matches": [
                    {
                        "id": day.toordinal(),
                        "kickoff": f"{day.isoformat()}T15:00:00Z",
                        "homeTeam": {"name": f"Home {day.toordinal()}"},
                        "awayTeam": {"name": "Alpha"},
                        "status": "FINISHED",
                        "score": {"fullTime": {"home": 2, "away": 1}},
                    }
                    for day in days
                ]
            }
        ).encode()
        return Page(url, "application/json", "", len(raw), 1, raw)

    connection.execute(
        """UPDATE football.official_source_scopes
           SET url=%s, adapter='STRUCTURED_MATCH_DATA', competition_id=%s, status='ENABLED',
               schedule_interval_hours=24
           WHERE scope_code='premier'""",
        ("https://api.example-data.com/v1/seasons/2025-26/matches", LEAGUE),
    )
    planned = historical_recovery.official_history_windows(connection, tmp_path, execute=False)
    assert planned["seasons"]["example_fa/premier"] == {"planned": 10}
    first = historical_recovery.official_history_windows(
        connection, tmp_path, execute=True, reader=lambda _base: fetch
    )["seasons"]["example_fa/premier"]
    # Newest first; the first season the publisher no longer serves ends the walk.
    assert [item["status"] for item in first["read"]] == ["COMPLETED", "COMPLETED", "FAILED"]
    assert [item["fixtures"] for item in first["read"][:2]] == [4, 4]
    assert first["stopped"] == "SEASON_UNAVAILABLE"
    stored = connection.execute(
        "SELECT count(*) FROM football.official_result_decisions WHERE scope_code='premier'"
    ).fetchone()
    assert stored == (8,)
    requested.clear()
    again = historical_recovery.official_history_windows(
        connection, tmp_path, execute=True, reader=lambda _base: fetch
    )["seasons"]["example_fa/premier"]
    assert [item["status"] for item in again["read"][:2]] == ["SETTLED", "SETTLED"]
    assert not any("/2024-25/" in url or "/2023-24/" in url for url in requested)
