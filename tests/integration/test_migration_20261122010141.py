"""Declarative HTML/PDF extraction mappings and mapping-versioned extractions (#436)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from football.product import official_sources as registry
from psycopg.types.json import Jsonb

from tests.integration.test_official_sources import LEAGUE, _admit, _reader, _scope, connection
from tests.support.official_pdf import text_pdf

__all__ = ["connection"]


HTML = (
    b"<table><tr><th>Date</th><th>Home</th><th>Score</th><th>Away</th></tr>"
    b"<tr><td>01/08/2030</td><td>Alpha</td><td>2-1</td><td>Beta</td></tr>"
    b"<tr><td>08/08/2030</td><td>Beta</td><td>0-0</td><td>Alpha</td></tr></table>"
)
MAPPING = {
    "version": 1,
    "columns": {"date": "Date", "home": "Home", "away": "Away", "score": "Score"},
    "date_formats": ["%d/%m/%Y"],
}


def test_html_scope_needs_a_declared_mapping_and_versions_extractions_by_it(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection.execute(
        "UPDATE football.official_source_scopes SET competition_id=%s WHERE scope_code='premier'",
        (LEAGUE,),
    )
    unmapped = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, reader=_reader("text/html", HTML)
    )
    assert unmapped["reason_code"] == "NO_SUPPORTED_ADAPTER"
    assert "Next: declare the results-table mapping." in unmapped["reason"]

    connection.execute(
        "UPDATE football.official_source_scopes SET extraction=%s WHERE scope_code='premier'",
        (Jsonb(MAPPING),),
    )
    mapped = registry.inspect_scope(
        connection, "example_fa", "premier", tmp_path, reader=_reader("text/html", HTML)
    )
    assert (mapped["status_after"], mapped["reason_code"]) == ("ENABLED", "AUTO_ADMITTED")
    assert _scope(connection)[1] == "HTML_RESULTS_TABLE"

    _admit(connection)
    connection.execute(
        "UPDATE football.official_source_scopes SET adapter='HTML_RESULTS_TABLE' "
        "WHERE scope_code='premier'"
    )
    first = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=False,
        reader=_reader("text/html", HTML),
    )
    assert (first["fixtures"], first["results"], first["raw_path"][-5:]) == (2, 2, ".html")

    # A corrected mapping is a new extraction beside the earlier one, once.
    connection.execute(
        "UPDATE football.official_source_scopes SET extraction=%s WHERE scope_code='premier'",
        (Jsonb(MAPPING | {"table_index": 0}),),
    )
    for _ in range(2):
        registry.reparse_scope(connection, "example_fa", "premier", tmp_path, run_id=None)
    digests = connection.execute(
        "SELECT count(DISTINCT settings_sha256), count(*) FROM football.official_source_extractions"
    ).fetchone()
    assert digests == (2, 2)


def test_scanned_pdf_is_classified_extraction_unavailable(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    summary = registry.inspect_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        reader=_reader("application/pdf", text_pdf([], scanned=True)),
    )
    assert (summary["status_after"], summary["reason_code"]) == (
        "ADAPTER_REQUIRED",
        "EXTRACTION_UNAVAILABLE",
    )
