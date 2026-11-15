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
def source_database(monkeypatch):
    monkeypatch.setattr(external_source_jobs, "SourceReader", FakeReader)
    with isolated_database() as url, psycopg.connect(url) as c:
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
