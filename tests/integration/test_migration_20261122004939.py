"""Verified kickoff timezones and immutable, versioned official extractions (#436)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest
from football.product import official_sources as registry

from tests.integration.test_official_sources import _admit, _reader, connection

__all__ = ["connection"]


TIMED_CSV = (
    b"Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
    b"X1,30/03/2030,19:30,Alpha,Beta,2,1\n"
    b"X1,27/10/2030,02:30,Beta,Alpha,0,0\n"
)


def test_verified_timezone_reextracts_retained_snapshots_without_rewriting_history(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _admit(connection)
    first = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=False,
        reader=_reader(raw=TIMED_CSV),
    )
    assert first["extraction"] == "NEW" and first["kickoff_timezone"] is None

    def extractions() -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in connection.execute(
                """SELECT kickoff_timezone, exact_kickoffs, date_only_kickoffs, finding_counts
                   FROM football.official_source_extractions ORDER BY extracted_at, extraction_id"""
            )
        ]

    # Unverified: both local times stay date-only and say why.
    assert extractions() == [(None, 0, 2, {"MF_NORM_TIMEZONE_REQUIRED": 2})]

    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            """UPDATE football.official_source_scopes SET kickoff_timezone='Europe/Madrid'
                   WHERE publisher_code='example_fa' AND scope_code='premier'"""
        )
    connection.execute(
        """UPDATE football.official_source_scopes SET kickoff_timezone='Europe/Madrid',
             kickoff_timezone_evidence='{"authority":"Example FA regulations",
               "evidence_url":"https://example-fa.org/regulations"}'
           WHERE publisher_code='example_fa' AND scope_code='premier'"""
    )
    reparsed = registry.reparse_scope(connection, "example_fa", "premier", tmp_path, run_id=None)
    assert (reparsed["snapshots"], reparsed["extractions_created"]) == (1, 1)
    # 19:30 on the spring-forward day is exact; 02:30 on the autumn change is ambiguous.
    assert extractions()[-1] == ("Europe/Madrid", 1, 1, {"MF_NORM_LOCAL_TIME_AMBIGUOUS": 1})
    assert extractions()[0][0] is None, "the earlier extraction is kept"

    again = registry.reparse_scope(connection, "example_fa", "premier", tmp_path, run_id=None)
    assert again["extractions_created"] == 0
    unchanged = registry.sync_scope(
        connection,
        "example_fa",
        "premier",
        tmp_path,
        run_id=None,
        scheduled=False,
        reader=_reader(raw=TIMED_CSV),
    )
    assert (unchanged["snapshot"], unchanged["extraction"]) == ("UNCHANGED", "UNCHANGED")
    assert len(extractions()) == 2
    with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
        connection.execute("UPDATE football.official_source_extractions SET fixtures=0")
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            """UPDATE football.official_source_scopes SET kickoff_timezone_evidence=
                 '{"authority":" ","evidence_url":"https://example-fa.org/r"}'
               WHERE publisher_code='example_fa' AND scope_code='premier'"""
        )
    events = connection.execute(
        """SELECT count(*) FROM football.official_source_events
           WHERE scope_code='premier' AND action='REEXTRACTED'"""
    ).fetchone()
    assert events == (1,)
