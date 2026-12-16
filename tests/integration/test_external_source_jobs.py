"""Real-database source jobs: onboarding repair, qualification and resumption."""

import json
from dataclasses import dataclass
from datetime import date

import psycopg
import pytest
from football.product import external_source_jobs
from football.product.external_source_jobs import run_review

from tests.integration.test_team_identity_correction import isolated_database

DAY = date(2026, 11, 15)
URL = "https://fixture-source.example.com/picks"


@dataclass(frozen=True)
class Page:
    body: str
    content_type: str
    url: str


def page_for(days: tuple[str, ...]) -> str:
    rows = [
        {"home": f"Home {day}", "away": "Away FC", "date": day, "prediction": "1"} for day in days
    ]
    return json.dumps({"predictions": rows})


class FakeReader:
    body = page_for(("2026-11-15", "2026-11-16"))

    def __init__(self, url: str) -> None:
        self.requests = 0
        self.bytes_read = 0

    def __call__(self, url: str) -> Page:
        self.requests += 1
        self.bytes_read += len(self.body)
        return Page(self.body, "application/json", URL)


@pytest.fixture
def source_database_url(monkeypatch):
    monkeypatch.setattr(external_source_jobs, "SourceReader", FakeReader)
    with isolated_database() as url:
        yield url


@pytest.fixture
def source_database(source_database_url):
    with psycopg.connect(source_database_url) as c:
        c.execute(
            """INSERT INTO football.external_prediction_sources
               (source_code,name,base_url,public_predictions,prediction_date_available,login_required,
                paid_content,automated_access_status,adapter_status,checked_at)
               VALUES ('fixture_source','Fixture Source',%s,false,false,false,false,
                       'REVIEW_REQUIRED','NOT_IMPLEMENTED',clock_timestamp())""",
            (URL,),
        )
        c.execute(
            """INSERT INTO football.external_source_settings(source_code,lifecycle,engine)
               VALUES ('fixture_source','DRAFT','DECLARATIVE')"""
        )
        c.commit()
        yield c


def settings(c):
    return c.execute(
        """SELECT lifecycle,candidate_version,approved_version
           FROM football.external_source_settings WHERE source_code='fixture_source'"""
    ).fetchone()


def qualified(c) -> bool:
    # The same rule as the API's qualifiedExternalTests.
    return c.execute(
        """SELECT count(*)>=2 AND bool_and(status='PASSED')
                  AND bool_or((evidence->>'accepted')::integer>0) FROM (
               SELECT DISTINCT ON (prediction_date) status,evidence
               FROM football.external_source_reviews r
               JOIN football.external_source_settings s USING(source_code)
               WHERE r.source_code='fixture_source' AND operation='TEST'
                 AND configuration_version IS NOT DISTINCT FROM s.candidate_version
                 AND (evidence->>'access_reviewed_at')::timestamptz=s.reviewed_at
               ORDER BY prediction_date,recorded_at DESC,review_id DESC) current_tests"""
    ).fetchone()[0]


def test_repair_previews_then_qualify_records_two_resumable_tests(source_database, monkeypatch):
    c = source_database
    inspected = run_review(c, "fixture_source", "REPAIR", DAY, "Africa/Lagos", DAY)
    assert inspected["status"] == "CANDIDATE"
    assert settings(c) == ("CONFIGURING", 1, None)
    evidence = inspected["evidence"]
    assert evidence["preview_days"] == {"2026-11-14": 0, "2026-11-15": 1, "2026-11-16": 1}
    assert evidence["adopted"] is True

    blocked = run_review(c, "fixture_source", "QUALIFY", DAY, "Africa/Lagos", DAY)
    assert blocked["status"] == "FAILED" and "access review" in str(blocked["issue"])
    assert not qualified(c)

    c.execute(
        """UPDATE football.external_source_settings SET rights_review='declared',
           reviewed_at=clock_timestamp() WHERE source_code='fixture_source'"""
    )
    c.commit()
    monkeypatch.setenv("MATCHFORGE_SYNC_RUN_ID", "00000000-0000-4000-8000-0000000000f1")
    result = run_review(c, "fixture_source", "QUALIFY", DAY, "Africa/Lagos", DAY)
    assert result["status"] == "PASSED", result
    assert [test["date"] for test in result["tests"]] == ["2026-11-15", "2026-11-16"]
    assert qualified(c)

    # A restarted run reuses its recorded tests instead of requesting the page again.
    before = c.execute("SELECT count(*) FROM football.external_source_reviews").fetchone()[0]
    again = run_review(c, "fixture_source", "QUALIFY", DAY, "Africa/Lagos", DAY)
    assert again["status"] == "PASSED"
    assert (
        c.execute("SELECT count(*) FROM football.external_source_reviews").fetchone()[0] == before
    )


def test_repair_keeps_the_approved_revision_and_rejects_unchanged_layouts(source_database):
    c = source_database
    run_review(c, "fixture_source", "REPAIR", DAY, "Africa/Lagos", DAY)
    c.execute(
        """UPDATE football.external_source_settings SET approved_version=1,lifecycle='ACTIVE'
           WHERE source_code='fixture_source'"""
    )
    c.commit()
    unchanged = run_review(c, "fixture_source", "REPAIR", DAY, "Africa/Lagos", DAY)
    assert unchanged["evidence"]["changed_mapping"] is False
    assert settings(c) == ("ACTIVE", 1, 1)

    FakeReader.body = json.dumps(
        {"items": [{"home": "Home", "away": "Away", "date": "2026-11-15", "prediction": "X"}]}
    )
    try:
        changed = run_review(c, "fixture_source", "REPAIR", DAY, "Africa/Lagos", DAY)
        preview = run_review(c, "fixture_source", "PREVIEW", DAY, "Africa/Lagos", DAY)
    finally:
        FakeReader.body = page_for(("2026-11-15", "2026-11-16"))
    assert changed["evidence"]["changed_mapping"] is True
    assert settings(c) == ("ACTIVE", 2, 1)
    assert preview["status"] == "PASSED", preview
    assert preview["evidence"]["mode"] == "preview" and preview["evidence"]["accepted"] == 1
    # Previewing the new candidate against the old layout explains the failure.
    stale = run_review(c, "fixture_source", "PREVIEW", DAY, "Africa/Lagos", DAY)
    assert stale["status"] == "FAILED" and stale["issue"] == "Configured row list was not found"


def test_collection_range_resumes_with_all_persisted_counts(
    source_database,
    source_database_url,
    monkeypatch,
):
    from football.product.external_source_collection import collect_registry

    c = source_database
    next_day = date(2026, 11, 16)
    run_review(c, "fixture_source", "REPAIR", DAY, "Africa/Lagos", DAY)
    c.execute(
        """UPDATE football.external_source_settings
        SET approved_version=1,lifecycle='ACTIVE',rights_review='declared'
        WHERE source_code='fixture_source'"""
    )
    c.commit()

    run_id = "00000000-0000-4000-8000-0000000000f2"
    monkeypatch.setenv("MATCHFORGE_SYNC_RUN_ID", run_id)
    first = collect_registry(source_database_url, next_day, DAY, "fixture_source", from_date=DAY)
    assert [attempt.requested_date for attempt in first] == [DAY, next_day]
    assert [attempt.publication.inserted for attempt in first] == [1, 1]
    assert [attempt.publication.captures for attempt in first] == [1, 1]
    assert [attempt.parsed for attempt in first] == [1, 1]

    resumed = collect_registry(source_database_url, next_day, DAY, "fixture_source", from_date=DAY)
    assert [attempt.publication for attempt in resumed] == [
        attempt.publication for attempt in first
    ]
    assert [attempt.parsed for attempt in resumed] == [1, 1]
    assert c.execute(
        """SELECT attempt.prediction_date,capture.observed_at=attempt.collected_at,
                  evidence.original_selection
        FROM football.external_prediction_collection_attempts attempt
        JOIN football.external_prediction_capture_evidence evidence
          ON evidence.collection_attempt_id=attempt.attempt_id
        JOIN football.external_prediction_captures capture USING(capture_id)
        WHERE attempt.sync_run_id=%s ORDER BY attempt.prediction_date""",
        (run_id,),
    ).fetchall() == [(DAY, True, "1"), (next_day, True, "1")]
    c.commit()

    monkeypatch.setenv("MATCHFORGE_SYNC_RUN_ID", "00000000-0000-4000-8000-0000000000f3")
    later = collect_registry(source_database_url, next_day, DAY, "fixture_source", from_date=DAY)
    assert [attempt.publication.inserted for attempt in later] == [0, 0]
    assert [attempt.publication.existing for attempt in later] == [1, 1]
    assert [attempt.publication.captures for attempt in later] == [1, 1]


def test_collection_persistence_failure_rolls_back_only_affected_date(
    source_database,
    source_database_url,
    monkeypatch,
):
    from football.product import external_source_collection as collection

    c = source_database
    next_day = date(2026, 11, 16)
    run_review(c, "fixture_source", "REPAIR", DAY, "Africa/Lagos", DAY)
    c.execute(
        """UPDATE football.external_source_settings
        SET approved_version=1,lifecycle='ACTIVE',rights_review='declared'
        WHERE source_code='fixture_source'"""
    )
    c.commit()
    retained = collection.retain_predictions

    def fail_one_date(connection, rows, **options):
        result = retained(connection, rows, **options)
        if rows[0].prediction_date == DAY:
            raise psycopg.IntegrityError("injected publication failure after writes")
        return result

    monkeypatch.setattr(collection, "retain_predictions", fail_one_date)
    first, second = collection.collect_registry(
        source_database_url, next_day, DAY, "fixture_source", from_date=DAY
    )
    assert first.outcome.status == "PERSISTENCE_FAILED"
    assert first.parsed == first.publication.persistence_failures == 1
    assert second.outcome.status == "ENABLED"
    assert second.publication.inserted == 1
    assert c.execute(
        """SELECT prediction_date FROM football.external_predictions
        WHERE source_code='fixture_source' ORDER BY prediction_date"""
    ).fetchall() == [(next_day,)]
    assert c.execute(
        """SELECT prediction_date,publication->>'persistence_failures'
        FROM football.external_prediction_collection_attempts
        WHERE source_code='fixture_source' ORDER BY prediction_date"""
    ).fetchall() == [(DAY, "1"), (next_day, "0")]


def test_deployed_pick_adapters_preserve_review_and_publish_exactly_once(
    source_database, source_database_url, monkeypatch
):
    from football.product import external_source_http
    from football.product.external_source_collection import collect_registry

    html = """<table><tr><th>15 Nov 26</th><th>Game</th><th>Pickz</th></tr>
      <tr><td></td><td>Example Home – Example Away</td><td>Home Win or Draw</td></tr></table>"""
    code = "freepickz_com"
    assert source_database.execute(
        "SELECT lifecycle,engine FROM football.external_source_settings WHERE source_code=%s",
        (code,),
    ).fetchone() == ("CONFIGURING", "CUSTOM")
    assert (
        collect_registry(source_database_url, DAY, DAY, code)[0].outcome.status == "SOURCE_DISABLED"
    )

    pages = []

    def fetch(reader, url):
        pages.append(url)
        reader.requests += 1
        return Page(html, "text/html", url)

    monkeypatch.setattr(external_source_http.SourceReader, "__call__", fetch)
    source_database.execute(
        """UPDATE football.external_source_settings SET lifecycle='ACTIVE'
           WHERE source_code=%s""",
        (code,),
    )
    source_database.commit()
    (first,) = collect_registry(source_database_url, DAY, date(2026, 11, 14), code)
    (second,) = collect_registry(source_database_url, DAY, DAY, code)
    assert (first.publication.inserted, second.publication.inserted) == (1, 0)
    assert pages == ["https://freepickz.com/sample-page/", "https://freepickz.com/"]
    assert source_database.execute(
        """SELECT market,selection,capture.original_selection,review.date_status,count(*)
           FROM football.external_predictions prediction
           JOIN football.external_prediction_captures USING(prediction_id)
           JOIN football.external_prediction_capture_evidence capture USING(capture_id)
           JOIN football.external_prediction_date_reviews review USING(prediction_id)
           WHERE prediction.source_code=%s GROUP BY 1,2,3,4""",
        (code,),
    ).fetchall() == [("DOUBLE_CHANCE", "HOME_OR_DRAW", "Home Win or Draw", "VERIFIED", 2)]


def test_eaglepredict_and_statarea_persist_through_retain_predictions(source_database_url):
    import html as html_lib
    from datetime import UTC, datetime

    from football.product.external_prediction_eaglepredict import parse_eaglepredict
    from football.product.external_prediction_statarea import parse_statarea
    from football.product.external_predictions import retain_predictions

    target_day = date(2026, 12, 16)
    observed_at = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    snapshot = html_lib.escape(
        json.dumps({"data": {"selectedDate": "2026-12-16", "timezone": "Africa/Lagos"}}),
        quote=True,
    )
    ld_json = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "itemListElement": [
                {
                    "@type": "SportsEvent",
                    "startDate": "2026-12-16T18:30:00.000000Z",
                    "location": {"@type": "Place", "name": "Premier League"},
                    "homeTeam": {"@type": "SportsTeam", "name": "Arsenal"},
                    "awayTeam": {"@type": "SportsTeam", "name": "Chelsea"},
                }
            ],
        }
    )
    eagle_html = f"""<!doctype html><html>
      <head><script type="application/ld+json">{ld_json}</script></head>
      <body>
      <div wire:snapshot="{snapshot}">
        <div><a href="https://eaglepredict.com/predictions/league/england-premier-league/">
          Premier League</a></div>
        <div class="card">
          <a href="https://eaglepredict.com/predictions/match/arsenal-vs-chelsea-16-12-2026/">
            <div class="grid" data-f-id="8641562">
              <div class="flex items-center">
                <div><p>19:30</p></div>
                <div class="ml-auto text-right">Arsenal</div>
              </div>
              <div><span>-</span></div>
              <div class="flex items-center"><img alt="Chelsea" /><div>Chelsea</div></div>
            </div>
          </a>
          <span class="btn-prediction-calendar">Arsenal Win</span>
        </div>
      </div></body></html>"""
    statarea_html = """<!doctype html><html>
      <head><meta name="pubdate" content="2026-12-16"></head>
      <body><div class="competition">
        <div class="header"><div class="name">ENGLAND - PREMIER LEAGUE</div></div>
        <div class="body"><div class="match" id="1780131">
          <div class="matchrow">
            <div class="tip"><div class="value"><div class="type1">1</div></div></div>
            <div class="teams">
              <div class="ownheader">2026-12-16 20:00</div>
              <div class="hostteam"><div class="name"><a href="#">Liverpool</a></div></div>
              <div class="guestteam"><div class="name"><a href="#">Bournemouth</a></div></div>
            </div>
          </div>
        </div></div>
      </div></body></html>"""

    cases = [
        (
            "eaglepredict",
            "8641562",
            parse_eaglepredict(
                eagle_html, target_day, "https://eaglepredict.com/predictions/straight-win/"
            ),
        ),
        (
            "statarea",
            "1780131",
            parse_statarea(
                statarea_html,
                target_day,
                "https://www.statarea.com/predictions/date/2026-12-16/competition",
            ),
        ),
    ]
    with psycopg.connect(source_database_url) as conn:
        for code, expected_fixture_id, rows in cases:
            assert len(rows) == 1
            pub = retain_predictions(
                conn,
                rows,
                source_code=code,
                collected_at=observed_at,
                commit=True,
                date_validated=True,
            )
            assert pub.inserted == 1
            assert pub.persistence_failures == 0
            assert conn.execute(
                """SELECT provider_code, provider_fixture_id
                   FROM football.external_predictions WHERE source_code=%s""",
                (code,),
            ).fetchall() == [(code, expected_fixture_id)]
            assert conn.execute(
                """SELECT e.provider_code, e.provider_fixture_id
                   FROM football.external_prediction_fixture_evidence e
                   JOIN football.external_predictions p USING (prediction_id)
                   WHERE p.source_code=%s""",
                (code,),
            ).fetchall() == [(code, expected_fixture_id)]


def test_btfstats_and_missing_provider_ids_persist_through_retain_predictions(
    source_database_url,
):
    import html as html_lib
    from collections import Counter
    from datetime import UTC, datetime

    from football.product.external_prediction_eaglepredict import parse_eaglepredict
    from football.product.external_prediction_providers import btfstats_page_url, parse_btfstats
    from football.product.external_prediction_statarea import parse_statarea
    from football.product.external_predictions import retain_predictions

    target_day = date(2026, 12, 16)
    observed_at = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    btfstats_url = btfstats_page_url(target_day, target_day)
    btfstats_payload = json.dumps(
        {
            "date": "2026-12-16",
            "timezone": "UTC",
            "fixtures": [
                {
                    "id": 2866923,
                    "ts": 1797323400,
                    "country": "Australia",
                    "league": "A-League Men",
                    "home": "Adelaide United",
                    "away": "Brisbane Roar Fc",
                    "tips": [{"p": "FT", "type": 0, "sel": "Away", "o": 3.2, "b": "bet365"}],
                },
                {
                    "id": None,
                    "ts": 1797361200,
                    "country": "England",
                    "league": "League Two",
                    "home": "Colchester",
                    "away": "Port Vale",
                    "tips": [{"p": "FT", "type": 1, "sel": "Over 2.5"}],
                },
                {
                    "id": "",
                    "ts": 1797361200,
                    "country": "England",
                    "league": "League One",
                    "home": "Bolton",
                    "away": "Wigan",
                    "tips": [{"p": "FT", "type": 4, "sel": "GG"}],
                },
            ],
        }
    )
    snapshot = html_lib.escape(
        json.dumps({"data": {"selectedDate": "2026-12-16", "timezone": "Africa/Lagos"}}),
        quote=True,
    )
    ld_json = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "itemListElement": [
                {
                    "@type": "SportsEvent",
                    "startDate": "2026-12-16T18:30:00.000000Z",
                    "location": {"@type": "Place", "name": "Premier League"},
                    "homeTeam": {"@type": "SportsTeam", "name": "Manchester City"},
                    "awayTeam": {"@type": "SportsTeam", "name": "Tottenham"},
                }
            ],
        }
    )
    eagle_missing_html = f"""<!doctype html><html>
      <head><script type="application/ld+json">{ld_json}</script></head>
      <body>
      <div wire:snapshot="{snapshot}">
        <div><a href="https://eaglepredict.com/predictions/league/england-premier-league/">
          Premier League</a></div>
        <div class="card">
          <div class="grid" data-f-id="">
            <div class="flex items-center">
              <div><p>19:30</p></div>
              <div class="ml-auto text-right">Manchester City</div>
            </div>
            <div><span>-</span></div>
            <div class="flex items-center"><img alt="Tottenham" /><div>Tottenham</div></div>
          </div>
          <span class="btn-prediction-calendar">Manchester City Win</span>
        </div>
      </div></body></html>"""
    statarea_missing_html = """<!doctype html><html>
      <head><meta name="pubdate" content="2026-12-16"></head>
      <body><div class="competition">
        <div class="header"><div class="name">SPAIN - LA LIGA</div></div>
        <div class="body"><div class="match" id="">
          <div class="matchrow">
            <div class="tip"><div class="value"><div class="type1">1</div></div></div>
            <div class="teams">
              <div class="ownheader">2026-12-16 20:00</div>
              <div class="hostteam"><div class="name"><a href="#">Real Madrid</a></div></div>
              <div class="guestteam"><div class="name"><a href="#">Barcelona</a></div></div>
            </div>
          </div>
        </div></div>
      </div></body></html>"""

    btf_rows = parse_btfstats(btfstats_payload, target_day, btfstats_url, Counter())
    eagle_rows = parse_eaglepredict(
        eagle_missing_html, target_day, "https://eaglepredict.com/predictions/straight-win/"
    )
    statarea_rows = parse_statarea(
        statarea_missing_html,
        target_day,
        "https://www.statarea.com/predictions/date/2026-12-16/competition",
    )
    assert len(btf_rows) == 3
    assert len(eagle_rows) == 1
    assert len(statarea_rows) == 1

    with psycopg.connect(source_database_url) as conn:
        btf_pub = retain_predictions(
            conn,
            btf_rows,
            source_code="btfstats",
            collected_at=observed_at,
            commit=True,
            date_validated=True,
        )
        assert btf_pub.inserted == 3
        assert btf_pub.persistence_failures == 0

        # Idempotent retry must not insert duplicates or fail.
        btf_retry = retain_predictions(
            conn,
            btf_rows,
            source_code="btfstats",
            collected_at=observed_at,
            commit=True,
            date_validated=True,
        )
        assert btf_retry.inserted == 0
        assert btf_retry.existing == 3
        assert btf_retry.persistence_failures == 0

        assert conn.execute(
            """SELECT home_team_text, provider_code, provider_fixture_id
               FROM football.external_predictions
               WHERE source_code='btfstats'
               ORDER BY home_team_text"""
        ).fetchall() == [
            ("Adelaide United", "btfstats", "2866923"),
            ("Bolton", None, None),
            ("Colchester", None, None),
        ]
        assert conn.execute(
            """SELECT p.home_team_text, e.provider_code, e.provider_fixture_id
               FROM football.external_prediction_fixture_evidence e
               JOIN football.external_predictions p USING (prediction_id)
               WHERE p.source_code='btfstats'
               ORDER BY p.home_team_text"""
        ).fetchall() == [
            ("Adelaide United", "btfstats", "2866923"),
            ("Bolton", None, None),
            ("Colchester", None, None),
        ]

        for code, expected_home, rows in (
            ("eaglepredict", "Manchester City", eagle_rows),
            ("statarea", "Real Madrid", statarea_rows),
        ):
            pub = retain_predictions(
                conn,
                rows,
                source_code=code,
                collected_at=observed_at,
                commit=True,
                date_validated=True,
            )
            assert pub.inserted == 1
            assert pub.persistence_failures == 0
            assert conn.execute(
                """SELECT provider_code, provider_fixture_id
                   FROM football.external_predictions
                   WHERE source_code=%s AND home_team_text=%s""",
                (code, expected_home),
            ).fetchall() == [(None, None)]


def test_btfstats_scenario_persistence_survives_incomplete_fetch_and_merge(
    source_database_url,
):
    from collections import Counter
    from datetime import UTC, datetime
    from uuid import uuid4

    from football.product.external_prediction_providers import btfstats_page_url, parse_btfstats
    from football.product.external_prediction_recovery import refresh_prediction_binding
    from football.product.external_predictions import retain_predictions
    from psycopg.types.json import Jsonb

    target_day = date(2026, 12, 16)
    observed_at = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    later_at = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
    url = btfstats_page_url(target_day, target_day)
    payload = json.dumps(
        {
            "date": "2026-12-16",
            "timezone": "UTC",
            "fixtures": [
                {
                    "id": 2932032,
                    "ts": 1797433200,
                    "country": "Egypt",
                    "league": "Premier League",
                    "home": "Al Mokawloon Al Arab",
                    "away": "Modern Sport Fc",
                    "g5": [2.2, 2.2, 3.0, 2.2],
                    "card": {"sc": [1, 0], "scp": 13, "rule": "few", "xh": 1.19, "xa": 1.0},
                    "tips": [],
                },
                {
                    "id": 9999999,
                    "ts": 1797433200,
                    "country": "Egypt",
                    "league": "Premier League",
                    "home": "Unknown Home",
                    "away": "Unknown Away",
                    "card": {"sc": [2, 1]},
                    "tips": [],
                },
            ],
        }
    )
    rows = parse_btfstats(payload, target_day, url, Counter())
    assert len(rows) == 2

    with psycopg.connect(source_database_url) as conn:
        first_pub = retain_predictions(
            conn,
            rows,
            source_code="btfstats",
            collected_at=observed_at,
            commit=True,
            date_validated=True,
        )
        assert first_pub.inserted == 2
        assert first_pub.persistence_failures == 0

        # Incomplete subsequent fetch (e.g., little-data/empty payload) leaves stored rows intact.
        incomplete_rows = parse_btfstats(
            json.dumps({"date": "2026-12-16", "timezone": "UTC", "fixtures": []}),
            target_day,
            url,
            Counter(),
        )
        assert incomplete_rows == []
        empty_pub = retain_predictions(
            conn,
            incomplete_rows,
            source_code="btfstats",
            collected_at=later_at,
            commit=True,
            date_validated=True,
        )
        assert empty_pub.inserted == 0
        assert (
            conn.execute(
                """SELECT count(*) FROM football.external_predictions
                   WHERE source_code='btfstats' AND market='CORRECT_SCORE'"""
            ).fetchone()[0]
            == 2
        )

        # Unmapped native IDs remain UNMATCHED rather than bypassing identity resolution.
        stored = conn.execute(
            """SELECT prediction_id, selection, match_status, provider_metadata
               FROM football.external_predictions
               WHERE source_code='btfstats' AND provider_fixture_id='2932032'"""
        ).fetchone()
        assert stored is not None
        prediction_id, selection, match_status, metadata = stored
        assert selection == "SCORE_1_0"
        assert match_status == "UNMATCHED"
        assert metadata["avg_goals"]["home_last5"] == 2.2

        # Verified mapping + DUPLICATE_RESOLVED merge keeps prediction bound to representative.
        comp_id = conn.execute(
            "INSERT INTO football.competitions DEFAULT VALUES RETURNING id"
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO football.product_competitions
               (competition_id, name, country, continent, competition_type, season_label,
                availability_status, source_roles, updated_at)
               VALUES (%s, 'Premier League', 'Egypt', 'Africa', 'LEAGUE', '2026/27',
                       'NOT_ENOUGH_HISTORY', '{}'::jsonb, clock_timestamp())""",
            (comp_id,),
        )
        season_id = conn.execute(
            "INSERT INTO football.seasons (competition_id) VALUES (%s) RETURNING id",
            (comp_id,),
        ).fetchone()[0]
        home_id = conn.execute("INSERT INTO football.teams DEFAULT VALUES RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO football.product_teams (team_id, name, country, updated_at) "
            "VALUES (%s, 'Al Mokawloon Al Arab', 'Egypt', clock_timestamp())",
            (home_id,),
        )
        away_id = conn.execute("INSERT INTO football.teams DEFAULT VALUES RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO football.product_teams (team_id, name, country, updated_at) "
            "VALUES (%s, 'Modern Sport Fc', 'Egypt', clock_timestamp())",
            (away_id,),
        )
        kickoff = datetime.fromtimestamp(1797433200, tz=UTC)
        member_fixture = conn.execute(
            "INSERT INTO football.matches (competition_id, season_id) VALUES (%s, %s) RETURNING id",
            (comp_id, season_id),
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO football.product_fixtures
               (fixture_id, competition_id, home_team_id, away_team_id,
                kickoff_at, status, forecast_availability, identity_status, updated_at)
               VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'FORECAST_AVAILABLE',
                       'VERIFIED', clock_timestamp())""",
            (member_fixture, comp_id, home_id, away_id, kickoff),
        )
        rep_fixture = conn.execute(
            "INSERT INTO football.matches (competition_id, season_id) VALUES (%s, %s) RETURNING id",
            (comp_id, season_id),
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO football.product_fixtures
               (fixture_id, competition_id, home_team_id, away_team_id,
                kickoff_at, status, forecast_availability, identity_status, updated_at)
               VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'FORECAST_AVAILABLE',
                       'VERIFIED', clock_timestamp())""",
            (rep_fixture, comp_id, home_id, away_id, kickoff),
        )
        provider_id = conn.execute(
            """INSERT INTO football.providers (id, code, name, source_type)
               VALUES (uuidv7(), 'btfstats', 'BTFStats', 'http_api')
               ON CONFLICT (code) DO UPDATE SET name=EXCLUDED.name
               RETURNING id"""
        ).fetchone()[0]
        snapshot_id = conn.execute(
            """INSERT INTO football.source_snapshots
               (provider_id, source_identity, source_revision, acquired_at,
                manifest_path, manifest_sha256, status)
               VALUES (%s, 'btfstats-test', 'v1', %s, 'test.json', %s, 'validated')
               RETURNING id""",
            (provider_id, observed_at, uuid4().hex * 2),
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO football.match_provider_mappings
               (id, match_id, provider_id, provider_match_id, valid_from, valid_to,
                first_seen_at, last_seen_at, mapping_method, mapping_confidence,
                source_snapshot_id)
               VALUES (uuidv7(), %s, %s, '2932032', %s, NULL, %s, %s, 'deterministic', 1, %s)""",
            (member_fixture, provider_id, kickoff, observed_at, observed_at, snapshot_id),
        )
        conn.execute(
            """INSERT INTO football.fixture_identity_resolutions
               (canonical_real_fixture_id, member_fixture_id, representative_fixture_id,
                resolution_status, resolution_reason, evidence_json, evidence_sha256,
                resolution_version, created_at)
               VALUES (%s, %s, %s, 'DUPLICATE_RESOLVED', 'Merged duplicate fixture',
                       %s, %s, 'test', %s)""",
            (
                rep_fixture,
                member_fixture,
                rep_fixture,
                Jsonb({"reason": "test merge"}),
                uuid4().hex * 2,
                observed_at,
            ),
        )
        refresh_prediction_binding(conn, prediction_id)
        conn.commit()

        bound = conn.execute(
            """SELECT binding.fixture_id, binding.match_status,
                      binding.evidence->>'effective_fixture_id'
               FROM football.external_prediction_bindings binding
               WHERE binding.prediction_id=%s
                 AND NOT EXISTS (
                     SELECT 1 FROM football.external_prediction_bindings succ
                     WHERE succ.previous_binding_id=binding.binding_id
                 )""",
            (prediction_id,),
        ).fetchone()
        assert bound == (member_fixture, "MATCHED", str(rep_fixture))
