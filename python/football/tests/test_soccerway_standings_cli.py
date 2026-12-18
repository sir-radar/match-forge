"""Regression tests for Soccerway standings CLI structured JSON output."""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from unittest.mock import MagicMock

import psycopg
import pytest
from football.product import cli
from football.providers.base import ProviderFetchError


def _make_args() -> Namespace:
    return Namespace(
        command="soccerway-standings",
        database_url="postgres://postgres:postgres@127.0.0.1:5432/matchforge",
        report=False,
        competition=None,
        all=False,
        limit=5,
        force=False,
        delay_ms=0,
    )


def _mock_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = MagicMock()
    cm = MagicMock()
    cm.__enter__.return_value = conn
    cm.__exit__.return_value = False
    monkeypatch.setattr("football.product.cli.psycopg.connect", lambda *_a, **_kw: cm)


def test_soccerway_standings_cli_emits_single_line_valid_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _mock_connect(monkeypatch)
    monkeypatch.setattr(
        "football.product.soccerway_standings.sync_soccerway_standings",
        lambda *_a, **_kw: {
            "competitions_attempted": 2,
            "competitions_updated": 1,
            "tables_persisted": 2,
            "errors": [],
        },
    )

    rc = cli._run_soccerway_standings(_make_args())
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["tables_persisted"] == 2


def test_soccerway_standings_cli_empty_and_escaped_strings_and_stderr_logs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _mock_connect(monkeypatch)

    def _sync(*_a: object, **_kw: object) -> dict[str, object]:
        print("progress: syncing Atlético \"Peñarol\"\nnext", file=sys.stderr)
        return {
            "competitions_attempted": 0,
            "tables_persisted": 0,
            "errors": ['Atlético "Peñarol"\nline2'],
        }

    monkeypatch.setattr("football.product.soccerway_standings.sync_soccerway_standings", _sync)

    rc = cli._run_soccerway_standings(_make_args())
    captured = capsys.readouterr()
    assert rc == 0
    assert "progress:" in captured.err
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["competitions_attempted"] == 0
    assert parsed["errors"] == ['Atlético "Peñarol"\nline2']


def test_soccerway_standings_cli_failure_writes_stderr_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _mock_connect(monkeypatch)

    def _boom(*_a: object, **_kw: object) -> dict[str, object]:
        raise ProviderFetchError("Malformed Soccerway standings feed")

    monkeypatch.setattr("football.product.soccerway_standings.sync_soccerway_standings", _boom)

    rc = cli._run_soccerway_standings(_make_args())
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert "error: Malformed Soccerway standings feed" in captured.err


def test_soccerway_standings_cli_db_error_writes_stderr_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _db_boom(*_a: object, **_kw: object) -> object:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr("football.product.cli.psycopg.connect", _db_boom)

    rc = cli._run_soccerway_standings(_make_args())
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert "error: connection refused" in captured.err
