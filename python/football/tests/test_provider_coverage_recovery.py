"""Focused tests for evidence-sensitive requalification and Soccerway coverage recovery."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
from football.product import (
    cli,
    mapping_convergence,
    operational_observations,
    provider_coverage_recovery,
)
from football.product.provider_admission import PROVIDER_NOT_PERMITTED, ProviderSuspendedError
from football.product.provider_coverage_recovery import repair_provider_coverage_gaps
from psycopg import Connection


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, handlers: list[tuple[str, Any]] | None = None) -> None:
        self._handlers = handlers or []
        self.queries: list[tuple[str, Any]] = []
        self.commits = 0
        self.rollbacks = 0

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

    def rollback(self) -> None:
        self.rollbacks += 1

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_evidence_change_invalidation_and_external_priority_sql() -> None:
    for sql in (mapping_convergence._PROPOSALS, mapping_convergence._HELD_REPLAY_CANDIDATES):
        assert "team_provider_mappings" in sql
        assert "product_provider_competition_alignments" in sql
        assert "product_provider_discovery_knowledge" in sql
    assert "external_prediction_effective" in mapping_convergence._HELD_REPLAY_CANDIDATES
    assert mapping_convergence.MAX_CONVERGENCE_ATTEMPTS == 8

    # Ensure operational_observations fast-path checks the same evidence tables.
    conn = _FakeConnection(
        [
            ("SELECT greatest(", [(None,)]),
            ("FROM football.competition_provider_mappings", []),
            ("FROM football.native_latest_mapping_decisions", []),
        ]
    )
    sync = type(
        "_Sync",
        (),
        {
            "connection": conn,
            "provider_code": "soccerway",
            "kickoff_tolerance": timedelta(hours=2),
        },
    )()
    obs = type(
        "_Obs",
        (),
        {
            "provider_match_id": "sw-1",
            "provider_competition_id": "comp-1",
            "kickoff_at": datetime(2026, 12, 10, 15, 0, tzinfo=UTC),
        },
    )()
    operational_observations.OperationalObservationMixin._eligible_unchanged_held_natives(
        cast(Any, sync), [(0, cast(Any, obs))]
    )
    assert any("product_provider_discovery_knowledge" in sql for sql, _ in conn.queries)


def test_repair_refuses_suspended_provider(monkeypatch: Any, tmp_path: Path) -> None:
    def fail_perm(_conn: Any, provider: str, _op: str) -> None:
        raise ProviderSuspendedError(provider, "suspended (INTEGRITY)")

    monkeypatch.setattr(provider_coverage_recovery, "require_provider_permission", fail_perm)
    conn = _FakeConnection()
    res = repair_provider_coverage_gaps(
        cast(Connection[Any], conn), tmp_path, provider="openfootball"
    )
    assert res["status"] == PROVIDER_NOT_PERMITTED
    assert res["provider"] == "openfootball"


def test_repair_skips_when_advisory_lock_held(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(
        provider_coverage_recovery, "require_provider_permission", lambda *_a, **_kw: None
    )
    conn = _FakeConnection([("pg_try_advisory_lock", [(False,)])])
    res = repair_provider_coverage_gaps(cast(Connection[Any], conn), tmp_path, provider="soccerway")
    assert res["status"] == "SKIPPED_CONCURRENT_CLAIM"


def test_repair_soccerway_bidirectional_persists_learning_and_requalifies(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        provider_coverage_recovery, "require_provider_permission", lambda *_a, **_kw: None
    )
    audit_calls = iter(
        [
            {
                "audit_id": str(uuid4()),
                "providers": [{"provider": "soccerway", "canonical_mapped_count": 10}],
            },
            {
                "audit_id": str(uuid4()),
                "providers": [
                    {
                        "provider": "soccerway",
                        "canonical_mapped_count": 13,
                        "recovered_count": 3,
                    }
                ],
            },
        ]
    )
    monkeypatch.setattr(
        provider_coverage_recovery, "run_coverage_audit", lambda *_a, **_kw: next(audit_calls)
    )
    monkeypatch.setattr(
        "football.product.soccerway_recovery.repair_soccerway_mappings",
        lambda *_a, **_kw: {"checked": 2, "applied": 1, "due_after_batch": 0, "outcomes": {}},
    )
    monkeypatch.setattr(
        provider_coverage_recovery,
        "converge_provider_mappings",
        lambda *_a, **_kw: {"bound": 1, "declined": 0},
    )
    monkeypatch.setattr(
        provider_coverage_recovery,
        "replay_held_observations",
        lambda *_a, **_kw: {"bound": 1, "held": 0, "exhausted_count": 0},
    )
    comp_id = uuid4()
    monkeypatch.setattr(
        provider_coverage_recovery,
        "_run_soccerway_alternate_discovery",
        lambda *_a, **_kw: {
            "attempted_gaps": 3,
            "days_fetched": 1,
            "competition_passes": 1,
            "competition_ids": [comp_id],
            "errors": [],
        },
    )

    conn = _FakeConnection(
        [
            ("pg_try_advisory_lock", [(True,)]),
            ("UPDATE football.product_provider_coverage_gaps", [(2,)]),
        ]
    )
    res = repair_provider_coverage_gaps(
        cast(Connection[Any], conn),
        tmp_path,
        provider="soccerway",
        from_date=date(2026, 12, 10),
        to_date=date(2026, 12, 10),
    )
    assert res["status"] == "SUCCEEDED"
    assert res["verified_recovered"] == 3
    assert res["sibling_requalified"] == 2
    assert any("product_provider_discovery_knowledge" in sql for sql, _ in conn.queries)
    assert any("pg_advisory_unlock" in sql for sql, _ in conn.queries)


def test_repair_records_negative_finding_on_discovery_error(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        provider_coverage_recovery, "require_provider_permission", lambda *_a, **_kw: None
    )
    audit_calls = iter(
        [
            {"audit_id": str(uuid4()), "providers": [{"canonical_mapped_count": 5}]},
            {
                "audit_id": str(uuid4()),
                "providers": [{"canonical_mapped_count": 5, "recovered_count": 0}],
            },
        ]
    )
    monkeypatch.setattr(
        provider_coverage_recovery, "run_coverage_audit", lambda *_a, **_kw: next(audit_calls)
    )
    monkeypatch.setattr(
        "football.product.soccerway_recovery.repair_soccerway_mappings",
        lambda *_a, **_kw: {"checked": 0, "applied": 0, "due_after_batch": 0, "outcomes": {}},
    )
    monkeypatch.setattr(
        provider_coverage_recovery,
        "converge_provider_mappings",
        lambda *_a, **_kw: {"bound": 0, "declined": 0},
    )
    monkeypatch.setattr(
        provider_coverage_recovery,
        "replay_held_observations",
        lambda *_a, **_kw: {"bound": 0, "held": 0, "exhausted_count": 0},
    )
    monkeypatch.setattr(
        provider_coverage_recovery,
        "_run_soccerway_alternate_discovery",
        lambda *_a, **_kw: {
            "attempted_gaps": 1,
            "days_fetched": 0,
            "competition_passes": 0,
            "competition_ids": [],
            "errors": ["DATE_LISTING_ERROR:TimeoutError"],
        },
    )
    conn = _FakeConnection([("pg_try_advisory_lock", [(True,)])])
    res = repair_provider_coverage_gaps(cast(Connection[Any], conn), tmp_path, provider="soccerway")
    assert res["verified_recovered"] == 0
    assert any(
        "product_provider_discovery_knowledge" in sql and "NEGATIVE_FINDING" in str(params)
        for sql, params in conn.queries
    )


def test_cli_repair_and_retry_commands(monkeypatch: Any, capsys: Any) -> None:
    calls: list[dict[str, Any]] = []

    def fake_repair(_conn: Any, _root: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {
            "status": "SUCCEEDED",
            "provider": kwargs["provider"],
            "retry_only": kwargs["retry_only"],
        }

    monkeypatch.setattr(psycopg, "connect", lambda _url: _FakeConnection())
    monkeypatch.setattr(
        "football.product.provider_coverage_recovery.repair_provider_coverage_gaps",
        fake_repair,
    )

    assert (
        cli.main(
            [
                "--database-url",
                "postgresql://localhost/test",
                "repair-coverage-gaps",
                "--provider",
                "soccerway",
                "--date",
                "2026-12-10",
            ]
        )
        == 0
    )
    assert (
        cli.main(
            [
                "--database-url",
                "postgresql://localhost/test",
                "retry-recoverable-mappings",
                "--provider",
                "fotmob",
            ]
        )
        == 0
    )
    assert calls[0]["retry_only"] is False
    assert calls[1]["retry_only"] is True
    assert calls[1]["provider"] == "fotmob"
    first_json = capsys.readouterr().out.strip().split("}\n{")[0] + "}"
    assert json.loads(first_json)["status"] == "SUCCEEDED"


def test_release_lock_rolls_back_aborted_transaction_before_unlock() -> None:
    from football.product.provider_coverage_recovery import _release_lock
    from psycopg.pq import TransactionStatus

    events: list[str] = []

    class _Info:
        transaction_status = TransactionStatus.INERROR

    class _Conn:
        info = _Info()

        def rollback(self) -> None:
            events.append("rollback")
            self.info.transaction_status = TransactionStatus.IDLE

        def execute(self, sql: str, _params: Any = None) -> None:
            if self.info.transaction_status == TransactionStatus.INERROR:
                raise RuntimeError("InFailedSqlTransaction")
            events.append(f"execute:{sql.strip().split()[0]}")

        def commit(self) -> None:
            events.append("commit")

    _release_lock(_Conn(), "soccerway")  # type: ignore[arg-type]
    assert events == ["rollback", "execute:SELECT", "commit"]


def test_settle_native_collisions_exempts_intentional_file_aliases(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from football.product.schedule_corroboration import settle_native_collisions

    class _Conn:
        def __init__(self, log: list[str]) -> None:
            self.log = log

        def execute(self, sql: str, _params: Any = None) -> Any:
            self.log.append(sql)
            return SimpleNamespace(fetchall=list, fetchone=lambda: None)

    for provider in ("football_data_uk", "openfootball"):
        executed: list[str] = []
        sync = SimpleNamespace(provider_code=provider, connection=_Conn(executed))
        result = settle_native_collisions(sync)  # type: ignore[arg-type]
        assert result == {"superseded": 0, "held_ambiguous": 0, "skipped_intentional_aliases": 1}
        assert executed == []


def test_settle_native_collisions_settles_reissues_and_numeric_duplicates(
    monkeypatch: Any,
) -> None:
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from uuid import uuid4

    from football.product import schedule_corroboration

    t0 = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)
    snap_a = uuid4()
    snap_b = uuid4()
    fx_reissue = uuid4()
    fx_dup = uuid4()
    fx_conflict = uuid4()
    map_rows = [
        # Played vs unplayed reissue (e.g. 1648995 NS vs 1648998 FT)
        (
            fx_reissue,
            "1648995",
            "SCHEDULED",
            None,
            None,
            None,
            None,
            None,
            uuid4(),
            snap_a,
            t0,
            "deterministic",
            None,
        ),
        (
            fx_reissue,
            "1648998",
            "FINISHED",
            snap_b,
            "666",
            2,
            0,
            t0,
            uuid4(),
            snap_b,
            t0 + timedelta(days=1),
            "deterministic",
            t0,
        ),
        # Unconflicted numeric deterministic duplicate (e.g. 1285377 vs 1315303)
        (
            fx_dup,
            "1285377",
            None,
            None,
            None,
            None,
            None,
            None,
            uuid4(),
            snap_a,
            t0,
            "deterministic",
            None,
        ),
        (
            fx_dup,
            "1315303",
            None,
            None,
            None,
            None,
            None,
            None,
            uuid4(),
            snap_a,
            t0,
            "deterministic",
            None,
        ),
        # Conflicting played observations (different scores -> held_ambiguous)
        (
            fx_conflict,
            "9001",
            "FINISHED",
            snap_a,
            "1",
            1,
            0,
            t0,
            uuid4(),
            snap_a,
            t0,
            "deterministic",
            t0,
        ),
        (
            fx_conflict,
            "9002",
            "FINISHED",
            snap_b,
            "1",
            2,
            1,
            t0,
            uuid4(),
            snap_b,
            t0,
            "deterministic",
            t0,
        ),
    ]

    closed_ids: list[Any] = []
    recorded: list[tuple[str, str, dict[str, Any]]] = []

    class _Tx:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *_a: Any) -> None:
            return None

    class _Conn:
        def execute(self, sql: str, params: Any = None) -> Any:
            if "WITH provider AS" in sql:
                return SimpleNamespace(fetchall=lambda: map_rows)
            if "UPDATE football.match_provider_mappings" in sql:
                closed_ids.append(params[0])
            return SimpleNamespace(fetchall=list, fetchone=lambda: None)

        def commit(self) -> None:
            return None

        def transaction(self) -> _Tx:
            return _Tx()

    monkeypatch.setattr(schedule_corroboration, "acquire_locks", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        schedule_corroboration,
        "record_fixture_mapping_decision",
        lambda _c, prov, native, _obs, _snap, _fx, disp, _reason, ev: recorded.append(
            (prov, native, {"disp": disp, **ev})
        ),
    )

    sync = SimpleNamespace(provider_code="api_football", connection=_Conn())
    res = schedule_corroboration.settle_native_collisions(sync)  # type: ignore[arg-type]
    assert res == {"superseded": 2, "held_ambiguous": 1}
    assert len(closed_ids) == 2
    assert {r[1] for r in recorded} == {"1648995", "1285377"}
    assert all(r[2]["rule"] == schedule_corroboration.REISSUE_RULE for r in recorded)


def test_repair_all_providers_fans_out_and_isolates_failures(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from football.product import provider_coverage_recovery as mod

    called: list[tuple[str, bool]] = []

    def fake_single(
        _conn: Any,
        _root: Path,
        *,
        provider: str = "soccerway",
        retry_only: bool = False,
        **_kw: Any,
    ) -> dict[str, Any]:
        called.append((provider, retry_only))
        if provider == "soccerway":
            raise RuntimeError("transient soccerway timeout")
        return {
            "status": "SUCCEEDED",
            "provider": provider,
            "verified_recovered": 1 if provider == "btfscores" else 2,
        }

    conn = SimpleNamespace(
        execute=lambda _sql: SimpleNamespace(
            fetchall=lambda: [("soccerway",), ("btfscores",), ("fotmob",)]
        ),
        commit=lambda: None,
        rollback=lambda: None,
        info=SimpleNamespace(transaction_status=0),
    )
    orig = mod.repair_provider_coverage_gaps

    def dispatch(
        c: Any,
        root: Path,
        *,
        provider: str = "soccerway",
        retry_only: bool = False,
        **kw: Any,
    ) -> dict[str, Any]:
        if provider == "all":
            return orig(c, root, provider="all", retry_only=retry_only, **kw)
        return fake_single(c, root, provider=provider, retry_only=retry_only, **kw)

    monkeypatch.setattr(mod, "repair_provider_coverage_gaps", dispatch)
    res = orig(
        cast(Connection[Any], conn),
        tmp_path,
        provider="all",
        from_date=date(2026, 12, 18),
        to_date=date(2026, 12, 18),
        retry_only=True,
    )
    assert called == [("soccerway", True), ("btfscores", True), ("fotmob", True)]
    assert res["status"] == "PARTIAL"
    assert res["provider"] == "all"
    assert res["verified_recovered"] == 3
    assert "transient soccerway timeout" in res["errors"]["soccerway"]
    assert res["providers"]["btfscores"]["status"] == "SUCCEEDED"
    assert res["providers"]["fotmob"]["status"] == "SUCCEEDED"


def test_retry_recoverable_mappings_cli_defaults_to_all(monkeypatch: Any) -> None:
    from football.product import cli

    captured: dict[str, Any] = {}

    class _FakeConn:
        def __enter__(self) -> _FakeConn:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def fake_repair(_conn: Any, _root: Path, **kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"status": "SUCCEEDED", "provider": kwargs["provider"]}

    monkeypatch.setattr(psycopg, "connect", lambda _url: _FakeConn())
    monkeypatch.setattr(
        "football.product.provider_coverage_recovery.repair_provider_coverage_gaps",
        fake_repair,
    )
    assert (
        cli.main(
            [
                "--database-url",
                "postgresql://localhost/test",
                "retry-recoverable-mappings",
                "--date",
                "2026-12-18",
            ]
        )
        == 0
    )
    assert captured["provider"] == "all"
    assert captured["retry_only"] is True
