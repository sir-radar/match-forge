"""Regression tests for PR #1516 remediation (Phases 4, 5, and 9)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.product import (
    resolution_backlog_remediation,
    resolution_overview,
    resolution_recurrence,
)


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None, *, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchall(self) -> list[Any]:
        return list(self._rows)

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeTx:
    def __enter__(self) -> _FakeTx:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


class _ScriptedConnection:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.queries: list[tuple[str, Any]] = []
        self.commits = 0
        self.rollbacks = 0

    def transaction(self) -> _FakeTx:
        return _FakeTx()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        self.queries.append((query, params))
        return self._handler(query, params)


def test_overview_executor_has_at_least_10_workers() -> None:
    assert resolution_overview.OVERVIEW_EXECUTOR._max_workers >= 10


def _recurrence_query_response(query: str, now: datetime) -> _FakeResult:
    if "SELECT to_regclass" in query:
        return _FakeResult([(True,)])
    table_responses: list[tuple[str, str, Any]] = [
        ("product_team_merge_decisions", "count(DISTINCT absorbed_team_id)", [(200,)]),
        ("product_team_merge_decisions", "count(DISTINCT d.absorbed_team_id)", [(125,)]),
        (
            "product_team_merge_decisions",
            "SELECT DISTINCT ON",
            [(str(uuid4()), str(uuid4()), str(uuid4()), now, "soccerway", "soccerway_sync")],
        ),
        ("competition_identity_redirects", "count(DISTINCT competition_id)", [(10,)]),
        ("competition_identity_redirects", "count(DISTINCT r.competition_id)", [(2,)]),
        (
            "competition_identity_redirects",
            "SELECT DISTINCT ON",
            [(str(uuid4()), str(uuid4()), str(uuid4()), now, "fotmob", "CROSSWALK")],
        ),
        ("season_redirects", "count(DISTINCT source_season_id)", [(4,)]),
        ("season_redirects", "count(DISTINCT r.source_season_id)", [(1,)]),
        (
            "season_redirects",
            "SELECT DISTINCT ON",
            [(str(uuid4()), "2026/2027", str(uuid4()), now, "season_sync")],
        ),
        ("fixture_identity_resolutions", "resolved_units", [(50,)]),
        ("fixture_identity_resolutions", "count(DISTINCT unit_key)", [(3,)]),
        (
            "fixture_identity_resolutions",
            "SELECT DISTINCT ON",
            [
                (
                    str(uuid4()),
                    str(uuid4()),
                    str(uuid4()),
                    now,
                    "soccerway",
                    "soccerway_sync",
                    "deleted_fixture_recreated",
                )
            ],
        ),
        ("product_identity_admissions", "count(DISTINCT (entity_type, mapping_id))", [(20,)]),
        ("product_identity_admissions", "count(DISTINCT unit_key)", [(2,)]),
        (
            "product_identity_admissions",
            "SELECT DISTINCT ON",
            [(str(uuid4()), "team:1", str(uuid4()), now, "REVOKED", "soccerway")],
        ),
        (
            "external_prediction_context_matches",
            "SELECT DISTINCT ON",
            [
                (
                    str(uuid4()),
                    "external_prediction:1",
                    str(uuid4()),
                    now,
                    "POLICY:NEEDS_REVIEW",
                    "contextual_match_regressed",
                )
            ],
        ),
        ("external_prediction_context_matches", "WITH rec AS", [(2,)]),
        ("external_prediction_context_matches", "count(DISTINCT unit_key)", [(10,)]),
    ]
    for table, marker, rows in table_responses:
        if table in query and marker in query:
            return _FakeResult(rows)
    return _FakeResult([])


def test_recurrence_metrics_all_six_entities_and_over_100_without_truncation() -> None:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    conn = _ScriptedConnection(lambda q, _p: _recurrence_query_response(q, now))
    metrics = resolution_recurrence.recurrence_metrics(conn, window_days=30)  # type: ignore[arg-type]
    assert any("JOIN football.matches m ON m.id = f.fixture_id" in q for q, _ in conn.queries)
    assert any("dm.created_at > r.created_at" in q for q, _ in conn.queries)
    assert any("'CONTRADICTORY', 'UNRESOLVED', 'REVOKED'" in q for q, _ in conn.queries)
    assert any("external_prediction:%%" in q for q, _ in conn.queries)
    by_type = metrics["by_entity_type"]
    assert by_type["team"]["recurrence_count"] == 125
    assert by_type["team"]["resolved_count"] == 200
    assert by_type["team"]["recurrence_rate"] == 0.625
    assert by_type["provider_mapping"]["recurrence_count"] == 2
    assert by_type["external_prediction"]["recurrence_count"] == 2
    assert metrics["overall"]["recurrence_count"] == 135
    assert metrics["overall"]["resolved_count"] == 294
    assert any(
        ev["entity_type"] == "provider_mapping" and ev["provider_code"] == "soccerway"
        for ev in metrics["recent_recurrences"]
    )


def test_cleanup_synthetic_providers_preserves_admission_decisions_and_isolates_failures() -> None:
    p1 = uuid4()
    p2 = uuid4()
    failures: list[dict[str, Any]] = []

    def handler(query: str, params: Any) -> _FakeResult:
        if "DELETE FROM football.provider_admission_decisions" in query:
            raise AssertionError("must never delete from append-only provider_admission_decisions")
        if "SET LOCAL statement_timeout" in query:
            return _FakeResult([])
        if "SELECT p.id, p.code FROM football.providers p" in query:
            assert "provider_admission_decisions" in query
            assert "season_provider_mappings" in query
            assert "player_provider_mappings" in query
            return _FakeResult([(p1, "provider_bad"), (p2, "provider_ok")])
        if "DELETE FROM football.providers" in query:
            if params == (p1,):
                raise psycopg.errors.ForeignKeyViolation("fk_protected")
            return _FakeResult([], rowcount=1)
        return _FakeResult([])

    conn = _ScriptedConnection(handler)
    cleaned = resolution_backlog_remediation._cleanup_synthetic_providers(
        conn,
        failures=failures,
        deadline=1e12,  # type: ignore[arg-type]
    )
    assert cleaned == 1
    assert len(failures) == 1
    assert failures[0]["entity"] == "provider_bad"


def test_on_conflict_do_nothing_does_not_prematurely_drain_full_batch() -> None:
    rows = [
        ("prov", f"match-{i:04d}", uuid4(), uuid4(), datetime.now(UTC), uuid4()) for i in range(5)
    ]

    def handler(query: str, _params: Any) -> _FakeResult:
        if "SET LOCAL statement_timeout" in query:
            return _FakeResult([])
        if "WITH latest AS" in query:
            return _FakeResult(rows)
        if "ON CONFLICT (semantic_sha256) DO NOTHING" in query:
            return _FakeResult([], rowcount=0)
        return _FakeResult([])

    conn = _ScriptedConnection(handler)
    batch = resolution_backlog_remediation._reconcile_settled_natives_batch(
        conn,
        (),
        limit=5,  # type: ignore[arg-type]
    )
    assert batch["fetched"] == 5
    assert batch["inserted"] == 0
    assert batch["already_existing"] == 5
    assert batch["next_cursor"] == "prov\tmatch-0004"


def test_remaining_unresolved_reads_nested_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "_load_durable_checkpoints",
        lambda _conn: {},
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "_save_durable_checkpoint",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "_cleanup_synthetic_providers",
        lambda *_a, **_kw: 0,
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "_admit_pending_identities",
        lambda *_a, **_kw: ({}, True, None),
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "requalify_provisional_unlocked",
        lambda *_a, **_kw: [],
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "_reconcile_settled_natives_batch",
        lambda *_a, **_kw: {
            "fetched": 0,
            "inserted": 0,
            "already_existing": 0,
            "failed": 0,
            "next_cursor": None,
        },
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "_dispose_unbound_stale_natives_batch",
        lambda *_a, **_kw: {
            "fetched": 0,
            "inserted": 0,
            "already_existing": 0,
            "failed": 0,
            "next_cursor": None,
        },
    )
    monkeypatch.setattr(
        resolution_backlog_remediation,
        "dry_run_report",
        lambda _conn: {
            "dry_run": True,
            "candidates": {
                "synthetic_providers_to_clean": 1,
                "unresolved_identities_to_admit": 4,
                "provisional_fixtures_to_requalify": 2,
                "settled_natives_to_reconcile": 3,
                "unbound_future_or_historical_to_dispose": 5,
            },
        },
    )
    conn = _ScriptedConnection(lambda *_a: _FakeResult([]))
    result = resolution_backlog_remediation._run_remediation_steps(
        conn,
        Path("."),
        {},
        (),
        1e12,
        None,  # type: ignore[arg-type]
    )
    assert result["remaining_unresolved"] == 15
    assert result["status"] == "COMPLETED"


def test_admit_pending_identities_respects_deadline_and_preserves_cursor_on_error(
    monkeypatch: Any,
) -> None:
    calls: list[tuple[str, float | None]] = []

    def fake_admit(_conn: Any, _root: Path, provider: str, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append((provider, kwargs.get("deadline")))
        if provider == "fotmob":
            raise RuntimeError("transient error")
        return [{"disposition": "CROSSWALK"}]

    monkeypatch.setattr(resolution_backlog_remediation, "admit_provider_mappings", fake_admit)
    conn = _ScriptedConnection(lambda *_a: _FakeResult([("api_football",), ("fotmob",)]))

    # Stops immediately when stop() returns True after first provider
    admitted, completed, cursor = resolution_backlog_remediation._admit_pending_identities(
        conn,  # type: ignore[arg-type]
        Path("."),
        (),
        deadline=1e12,
        stop=lambda: len(calls) >= 1,
    )
    assert admitted == {"api_football": 1}
    assert completed is False
    assert cursor is None

    # Preserves last_cursor when a provider fails
    calls.clear()
    failures: list[dict[str, Any]] = []
    admitted2, completed2, cursor2 = resolution_backlog_remediation._admit_pending_identities(
        conn,  # type: ignore[arg-type]
        Path("."),
        (),
        deadline=1e12,
        stop=lambda: False,
        failures=failures,
    )
    assert admitted2 == {"api_football": 1}
    assert completed2 is False
    assert cursor2 == "fotmob"
    assert len(failures) == 1
