"""Repair guidance derived from an inspected official-source page."""

from __future__ import annotations

from football.product import official_source_repair as repair
from football.product.external_source_http import Page


def _page(url: str, raw: bytes, content_type: str = "text/html") -> Page:
    return Page(url, content_type, raw.decode(), len(raw), 1, raw)


RESULTS = (
    b"<table><tr><th>Date</th><th>Home Team</th><th>Score</th><th>Away Team</th></tr>"
    b"<tr><td>01/08/2030</td><td>Alpha</td><td>2-1</td><td>Beta</td></tr></table>"
)


def test_a_results_table_gets_a_suggested_mapping() -> None:
    tables = repair.tables_summary(_page("https://fa.org/results/", RESULTS))
    assert tables[0]["kind"] == "RESULTS"
    assert tables[0]["sample_rows"] == [["01/08/2030", "Alpha", "2-1", "Beta"]]
    assert tables[0]["suggested_mapping"] == {
        "version": 1,
        "columns": {"date": "Date", "home": "Home Team", "away": "Away Team", "score": "Score"},
        "date_formats": ["%d/%m/%Y"],
        "table_index": 0,
    }
    task = repair.development_task(
        _page("https://fa.org/results/", RESULTS), tables, [], "a" * 64, False
    )
    assert task["title"] == "Declare the results-table mapping"


def test_link_candidates_respect_gender_domain_and_name() -> None:
    raw = (
        b"<a href='/category/womens-national-league/'>Womens National League</a>"
        b"<a href='https://fa.org/national-league-results/'>National League results</a>"
        b"<a href='https://other.org/womens-national-league/'>Elsewhere</a>"
        b"<a href='/womens-national-league-fixtures/'>WNL fixtures</a>"
        b"<a href='/about/'>About</a>"
    )
    page = _page("https://fa.org/category/bpl/", raw)
    women = repair.link_candidates(page, {"name": "Women's National League", "gender": "WOMEN"})
    assert [item["url"] for item in women] == [
        "https://fa.org/womens-national-league-fixtures/",
        "https://fa.org/category/womens-national-league/",
    ]
    assert women[0]["role"] == "FIXTURE_SCHEDULE"
    men = repair.link_candidates(page, {"name": "National League", "gender": "MEN"})
    assert [item["url"] for item in men] == ["https://fa.org/national-league-results/"]


def test_a_news_page_gets_a_specific_task_with_candidates() -> None:
    page = _page("https://fa.org/news/", b"<p>News</p>")
    candidates = [{"url": "https://fa.org/wnl/"}]
    task = repair.development_task(page, repair.tables_summary(page), candidates, "b" * 64, False)
    assert "announcement" in task["body"] and "https://fa.org/wnl/" in task["body"]
    assert repair.tables_summary(_page("https://fa.org/x.json", b"{}", "application/json")) == []
