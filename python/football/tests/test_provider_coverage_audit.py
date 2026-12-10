"""Focused tests for provider-independent coverage audit and diagnostics."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, cast
from uuid import uuid4

import psycopg
from football.product import cli, provider_coverage_audit
from football.product.provider_admission import ProviderPermission
from football.product.provider_coverage_audit import CoverageAuditScope, run_coverage_audit
from psycopg import Connection


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, handlers: list[tuple[str, Any]]) -> None:
        self._handlers = handlers
        self.queries: list[tuple[str, Any]] = []
        self.commits = 0

    def execute(self, sql: str, params: Any = None) -> _FakeResult:
        self.queries.append((sql, params))
        for needle, result in self._handlers:
            if needle in sql:
                if callable(result):
                    return _FakeResult(result(sql, params))
                return _FakeResult(result)
        return _FakeResult([])

    def commit(self) -> None:
        self.commits += 1

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_coverage_audit_nullable_source_and_dedup_all_providers(monkeypatch: Any) -> None:
    perms = {
        ("soccerway", "FETCH"): ProviderPermission("soccerway", "FETCH", "FULL", (), 1),
        ("soccerway", "CANONICAL"): ProviderPermission("soccerway", "CANONICAL", "FULL", (), 1),
        ("openfootball", "FETCH"): ProviderPermission("openfootball", "FETCH", "NONE", (), 2),
        ("openfootball", "CANONICAL"): ProviderPermission(
            "openfootball", "CANONICAL", "NONE", (), 2
        ),
    }
    monkeypatch.setattr(
        provider_coverage_audit,
        "provider_permission",
        lambda _conn, code, op, **_kw: perms[(code, op)],
    )
    conn = _FakeConnection(
        [
            (
                "FROM football.providers",
                [
                    ("soccerway", "Soccerway", "file_download"),
                    ("openfootball", "OpenFootball", "git_repository"),
                ],
            ),
            (
                "FROM football.product_sync_runs",
                [({"2026-12-10": {"enumeration_complete": False, "fetched": 5, "failed": 1}}, 1)],
            ),
            ("FILTER (WHERE m.match_id IS NOT NULL)", [(10, 8, 2, 2)]),
            (
                "count(DISTINCT o.provider_match_id)",
                lambda _sql, p: [(8, 7, 1, 0)] if p["provider"] == "soccerway" else [(0, 0, 0, 0)],
            ),
            ("FILTER (WHERE EXISTS", [(10, 9)]),
        ]
    )
    scope = CoverageAuditScope(
        provider="all", from_date=date(2026, 12, 10), to_date=date(2026, 12, 10)
    )
    result = run_coverage_audit(cast(Connection[Any], conn), scope, persist=False)

    assert result["all_providers"]["reference_canonical_count"] == 10
    assert result["all_providers"]["any_provider_mapped_count"] == 9
    assert result["all_providers"]["reference_coverage_pct"] == 90.0

    by_code = {item["provider"]: item for item in result["providers"]}
    sw = by_code["soccerway"]
    assert sw["source_count"] is None
    assert sw["acquisition_pct"] is None
    assert sw["mapping_pct"] == 87.5
    assert sw["mapping_denominator"] == "acquired_count"
    assert sw["recoverable_gaps"] == 3  # 1 held + 2 canonical missing
    assert sw["blocked_count"] == 0

    of = by_code["openfootball"]
    assert of["permitted"] is False
    assert of["recoverable_gaps"] == 0
    assert of["blocked_count"] == 2
    assert of["mapping_pct"] is None


def test_coverage_audit_persists_gaps_recovers_absent_and_groups_diagnostics(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        provider_coverage_audit,
        "provider_permission",
        lambda _conn, code, op, **_kw: ProviderPermission(code, op, "FULL", (), 1),
    )
    audit_id = uuid4()
    fids = [uuid4(), uuid4(), uuid4()]
    comp_id = uuid4()
    conn = _FakeConnection(
        [
            ("FROM football.providers", [("soccerway", "Soccerway", "file_download")]),
            (
                "FROM football.product_sync_runs",
                [({"2026-12-10": {"enumeration_complete": True, "fetched": 10, "failed": 0}}, 0)],
            ),
            ("INSERT INTO football.product_provider_coverage_audits", [(audit_id,)]),
            ("FILTER (WHERE m.match_id IS NOT NULL)", [(10, 7, 1, 1)]),
            ("count(DISTINCT o.provider_match_id)", [(10, 10, 0, 0)]),
            (
                "WHERE m.match_id IS NULL",
                [
                    (
                        fid,
                        date(2026, 12, 10),
                        "England",
                        "Premier League",
                        comp_id,
                        "FINISHED",
                        "NO_VERIFIED_CANDIDATE",
                        None,
                    )
                    for fid in fids
                ],
            ),
            ("UPDATE football.product_provider_coverage_gaps", [(2,)]),
            ("FILTER (WHERE EXISTS", [(10, 7)]),
        ]
    )
    scope = CoverageAuditScope(
        provider="soccerway", from_date=date(2026, 12, 10), to_date=date(2026, 12, 10)
    )
    result = run_coverage_audit(cast(Connection[Any], conn), scope, persist=True)

    assert result["audit_id"] == str(audit_id)
    assert result["providers"][0]["source_count"] == 10
    assert result["providers"][0]["acquisition_pct"] == 100.0
    assert result["providers"][0]["recovered_count"] == 2
    assert result["providers"][0]["diagnostics_count"] == 1
    assert any("product_provider_discovery_knowledge" in sql for sql, _ in conn.queries)


def test_cli_coverage_audit_command(monkeypatch: Any, capsys: Any) -> None:
    captured: dict[str, Any] = {}

    def fake_audit(
        _conn: Any, scope: CoverageAuditScope, *, persist: bool = True
    ) -> dict[str, Any]:
        captured["provider"] = scope.provider
        captured["from_date"] = scope.from_date
        captured["to_date"] = scope.to_date
        captured["persist"] = persist
        return {"audit_id": None, "provider": scope.provider, "providers": []}

    monkeypatch.setattr(psycopg, "connect", lambda _url: _FakeConnection([]))
    monkeypatch.setattr(
        "football.product.provider_coverage_audit.run_coverage_audit",
        fake_audit,
    )

    rc = cli.main(
        [
            "--database-url",
            "postgresql://localhost/test",
            "coverage-audit",
            "--provider",
            "soccerway",
            "--date",
            "2026-12-10",
            "--no-persist",
        ]
    )
    assert rc == 0
    assert captured["provider"] == "soccerway"
    assert captured["from_date"] == date(2026, 12, 10)
    assert captured["to_date"] == date(2026, 12, 10)
    assert captured["persist"] is False
    payload = json.loads(capsys.readouterr().out)
    assert payload["provider"] == "soccerway"
