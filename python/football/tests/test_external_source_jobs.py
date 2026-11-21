from __future__ import annotations

import json
from datetime import date

import pytest
from football.product.external_source_inspection import candidate
from football.product.external_source_jobs import (
    Sample,
    preview_page,
    qualification_days,
    qualification_issue,
    sample_issue,
)

DAY = date(2026, 11, 15)
FIELDS = {"home": "home", "away": "away", "date": "date", "selection": "prediction"}


def test_qualification_prefers_populated_preview_days() -> None:
    assert qualification_days({}, DAY) == [DAY, date(2026, 11, 16)]
    assert qualification_days({"2026-11-14": 3, "2026-11-15": 0}, DAY) == [
        date(2026, 11, 14),
        DAY,
    ]
    assert qualification_days({"2026-11-14": 2, "2026-11-16": 5}, DAY) == [
        date(2026, 11, 14),
        date(2026, 11, 16),
    ]


def test_qualification_issue_names_the_blocker() -> None:
    passed = {"status": "PASSED", "accepted": 4, "issue": None}
    assert (
        qualification_issue([{"date": "2026-11-15", **passed}, {"date": "2026-11-16", **passed}])
        is None
    )
    failed = qualification_issue(
        [
            {"date": "2026-11-15", **passed},
            {"date": "2026-11-16", "status": "FAILED", "accepted": 0, "issue": "Blocked."},
        ]
    )
    assert failed is not None and "2026-11-16" in failed and "not activated" in failed
    empty = {"status": "PASSED", "accepted": 0, "issue": None}
    message = qualification_issue([{"date": "a", **empty}, {"date": "b", **empty}])
    assert message is not None and "empty" in message


def _sample(**changes: object) -> Sample:
    values: dict[str, object] = {
        "rows": (),
        "detected": 0,
        "rejected": {},
        "duplicates": 0,
        "conflicts": 0,
        "empty": False,
        "pages": 1,
        "requests": 1,
        "response_bytes": 10,
    }
    values.update(changes)
    return Sample(**values)  # type: ignore[arg-type]


def test_sample_issue_distinguishes_empty_rejected_and_conflicting_pages() -> None:
    assert sample_issue(_sample(empty=True), DAY) is None
    assert "No verified predictions" in str(sample_issue(_sample(), DAY))
    assert "date mismatch (2)" in str(sample_issue(_sample(rejected={"date mismatch": 2}), DAY))
    assert "conflicting" in str(sample_issue(_sample(conflicts=1), DAY))


def test_inspection_previews_the_fetched_page_around_the_prediction_day() -> None:
    config = candidate("json", "predictions", FIELDS, timezone="Africa/Lagos")
    body = json.dumps(
        {
            "predictions": [
                {"home": "Home FC", "away": "Away FC", "date": "2026-11-14", "prediction": "1"},
                {"home": "Other FC", "away": "Rivals", "date": "2026-11-14", "prediction": "X"},
            ]
        }
    )
    preview = preview_page(body, config, "https://example.com/picks", DAY)
    assert preview["preview_date"] == "2026-11-14"
    assert preview["accepted"] == 2
    assert preview["preview_days"] == {"2026-11-14": 2, "2026-11-15": 0, "2026-11-16": 0}
    rows = preview["rows"]
    assert isinstance(rows, list) and rows[0]["home_team"] == "Home FC"


def test_multipage_quarantine_preserves_independent_picks(monkeypatch: pytest.MonkeyPatch) -> None:
    from football.product.external_source_http import Page
    from football.product.external_source_jobs import Source, read_samples

    config = candidate("json", "picks", FIELDS, timezone="UTC")
    config["max_pages"] = 2
    config["next_page"] = "next"
    source = Source("test", "https://example.com", "DECLARATIVE", 1, config, "Reviewed", None)
    conflict = {"home": "A", "away": "B", "date": DAY.isoformat(), "prediction": "Home"}
    independent = {"home": "C", "away": "D", "date": DAY.isoformat(), "prediction": "Home"}
    payloads = {
        "https://example.com": {
            "picks": [conflict, {**conflict, "prediction": "Away"}],
            "next": "/2",
        },
        "https://example.com/2": {"picks": [conflict, independent], "next": "/3"},
    }

    class Reader:
        requests = 2
        bytes_read = 123

        def __call__(self, url: str) -> Page:
            body = json.dumps(payloads[url])
            return Page(url, "application/json", body, len(body), 1)

    monkeypatch.setattr("football.product.external_source_jobs.SourceReader", lambda _: Reader())
    sample = read_samples(source, config, DAY)
    assert sample.detected == 4 and sample.conflicts == 1
    assert [row.home_team for row in sample.rows] == ["C"]
    assert sample.rejected == {"pagination exceeded the approved page limit": 1}
    assert not sample.passed
    assert "pagination" in str(sample_issue(sample, DAY))
    assert "conflicting picks" in str(sample_issue(sample, DAY))
