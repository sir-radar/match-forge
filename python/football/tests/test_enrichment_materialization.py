"""Tests for canonical player and lineup materialization (PR 6)."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from football.product import enrichment_materialization as em


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, rowcount: int = 1) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


def test_ambiguous_player_mapping_stays_unresolved() -> None:
    p1, p2 = uuid4(), uuid4()

    def fake_exec(sql: str, *_a: object, **_kw: object) -> _FakeResult:
        if "FROM football.player_provider_mappings" in sql:
            return _FakeResult([("101", p1), ("101", p2)])
        return _FakeResult(rowcount=1)

    conn = SimpleNamespace(execute=fake_exec)
    resolved, unresolved = em._ensure_player_mappings(
        conn,  # type: ignore[arg-type]
        uuid4(),
        "fotmob",
        ["101"],
        uuid4(),
        datetime(2026, 12, 10, tzinfo=UTC),
    )
    assert resolved == {"101": None}
    assert unresolved == 1


def test_cross_team_contradictory_player_is_unresolved() -> None:
    writes: list[tuple[str, tuple[Any, ...]]] = []

    def fake_exec(sql: str, params: Any = ()) -> _FakeResult:
        if "FROM football.player_provider_mappings" in sql:
            return _FakeResult([])
        if "INSERT INTO football.product_lineup_players" in sql:
            writes.append((sql, tuple(params)))
        return _FakeResult(rowcount=1)

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    payload = {
        "homeTeam": {"starters": [{"id": 999, "positionStringShort": "GK"}]},
        "awayTeam": {"starters": [{"id": 999, "positionStringShort": "FWD"}]},
    }
    res = em.materialize_lineup_payload(
        SimpleNamespace(execute=fake_exec),  # type: ignore[arg-type]
        provider_code="fotmob",
        provider_id=uuid4(),
        fixture_id=uuid4(),
        home_team_id=uuid4(),
        away_team_id=uuid4(),
        kickoff_at=now,
        payload=payload,
        observed_at=now,
        known_at=now,
        snapshot_id=uuid4(),
        checksum="chk-1",
    )
    assert res["contradictory"] == 2
    assert all(p[1] == [None] and p[7] == ["UNRESOLVED"] for _, p in writes)


def test_record_materialization_state_never_writes_null_next_attempt_at() -> None:
    seen: list[str] = []

    def fake_exec(sql: str, *_a: object) -> _FakeResult:
        seen.append(sql)
        return _FakeResult()

    em._record_materialization_state(
        SimpleNamespace(execute=fake_exec),  # type: ignore[arg-type]
        "fotmob",
        uuid4(),
        error=None,
    )
    assert "THEN NULL" not in seen[0]
    assert "THEN clock_timestamp()" in seen[0]


def test_idempotent_reexecution_and_correction_append_only() -> None:
    seen_lineups: set[tuple[Any, ...]] = set()
    modes: list[str] = []

    def fake_exec(sql: str, params: Any = ()) -> _FakeResult:
        if "FROM football.player_provider_mappings" in sql:
            return _FakeResult([])
        if "INSERT INTO football.product_lineup_observations" in sql:
            key = (params[1], params[2], params[4], params[13])
            if key in seen_lineups:
                return _FakeResult(rowcount=0)
            seen_lineups.add(key)
            modes.append(str(params[4]))
        return _FakeResult(rowcount=1)

    conn = SimpleNamespace(execute=fake_exec)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    fid, hid, aid, pid, snap = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    payload = {"homeTeam": {"starters": [{"id": 10, "position": "G"}]}}

    first = em.materialize_lineup_payload(
        conn,  # type: ignore[arg-type]
        provider_code="fotmob",
        provider_id=pid,
        fixture_id=fid,
        home_team_id=hid,
        away_team_id=aid,
        kickoff_at=now,
        payload=payload,
        observed_at=now,
        known_at=now,
        snapshot_id=snap,
        checksum="chk-a",
    )
    repeat = em.materialize_lineup_payload(
        conn,  # type: ignore[arg-type]
        provider_code="fotmob",
        provider_id=pid,
        fixture_id=fid,
        home_team_id=hid,
        away_team_id=aid,
        kickoff_at=now,
        payload=payload,
        observed_at=now,
        known_at=now,
        snapshot_id=snap,
        checksum="chk-a",
    )
    corrected = em.materialize_lineup_payload(
        conn,  # type: ignore[arg-type]
        provider_code="fotmob",
        provider_id=pid,
        fixture_id=fid,
        home_team_id=hid,
        away_team_id=aid,
        kickoff_at=now,
        payload={"homeTeam": {"subs": [{"id": 11}]}},
        observed_at=now + timedelta(minutes=5),
        known_at=now + timedelta(minutes=5),
        snapshot_id=snap,
        checksum="chk-b",
    )
    assert first["lineups"] == 1
    assert repeat["lineups"] == 0
    assert corrected["lineups"] == 1
    assert modes == ["CONFIRMED", "UNKNOWN"]


def test_soccerway_observations_payload_materializes_consistently() -> None:
    hid, aid = uuid4(), uuid4()
    payload = {
        "observations": [
            {
                "team": {"canonical_id": str(hid)},
                "player": {"provider_native_id": "sw-1"},
                "position": "GK",
                "source_record_key": "json:/.../players/0",
            },
            {
                "team": {"canonical_id": str(aid)},
                "player": {"provider_native_id": "sw-2"},
                "position": None,
                "source_record_key": "json:/.../players/11",
            },
        ]
    }
    sides = em._extract_soccerway_sides(payload, hid, aid)
    assert len(sides) == 2
    roles = {tid: plist[0][1] for tid, _, plist in sides}
    assert roles == {hid: "STARTER", aid: "BENCH"}


def test_concurrent_pass_lock_and_partial_failure_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn_locked = SimpleNamespace(
        execute=lambda _sql, *_a: _FakeResult([(False,)]),
        commit=lambda: None,
    )
    locked_out = em.materialize_retained_lineups(conn_locked, provider_code="fotmob")  # type: ignore[arg-type]
    assert locked_out["skipped_reason"] == "CONCURRENT_PASS"

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    r1, r2 = uuid4(), uuid4()
    f1, f2 = uuid4(), uuid4()
    states: list[tuple[UUID, str | None]] = []

    def fake_exec(sql: str, *_a: object) -> _FakeResult:
        if "pg_try_advisory_lock" in sql:
            return _FakeResult([(True,)])
        if "FROM football.providers" in sql:
            return _FakeResult([(uuid4(),)])
        if "FROM football.product_uncontested_provider_resources" in sql:
            return _FakeResult(
                [
                    (r1, f1, uuid4(), uuid4(), now, {}, now, now, uuid4(), "c1"),
                    (r2, f2, uuid4(), uuid4(), now, {}, now, now, uuid4(), "c2"),
                ]
            )
        return _FakeResult([])

    def fake_mat(_conn: object, **kw: object) -> dict[str, int]:
        if kw["fixture_id"] == f1:
            raise ValueError("corrupt payload")
        return {"lineups": 0, "players": 0, "unresolved": 0, "contradictory": 0}

    monkeypatch.setattr(em, "materialize_lineup_payload", fake_mat)
    monkeypatch.setattr(
        em,
        "_record_materialization_state",
        lambda _c, _p, rid, error: states.append((rid, error)),
    )
    conn = SimpleNamespace(execute=fake_exec, commit=lambda: None, transaction=nullcontext)
    out = em.materialize_retained_lineups(conn, provider_code="fotmob", limit=10)  # type: ignore[arg-type]
    assert out["failed"] == 1 and out["rejected"] == 1 and out["processed"] == 2
    assert states == [(r1, "corrupt payload"), (r2, "EMPTY_OR_UNPARSEABLE_LINEUPS")]


def test_point_in_time_lineups_enforces_cutoff_and_pre_match_guard() -> None:
    seen_params: list[tuple[Any, ...]] = []
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    def fake_exec(_sql: str, params: tuple[Any, ...]) -> _FakeResult:
        seen_params.append(params)
        return _FakeResult([])

    fid = uuid4()
    res = em.point_in_time_lineups(
        SimpleNamespace(execute=fake_exec),  # type: ignore[arg-type]
        fid,
        knowledge_cutoff=now,
        pre_match_only=True,
    )
    assert res == []
    assert seen_params == [(fid, now, True)]


def test_cli_materialize_enrichment_skips_disabled_provider_without_blocking(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from football.product import cli, enrichment_materialization, provider_admission

    class _FakeConn:
        def __enter__(self) -> _FakeConn:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

        def commit(self) -> None:
            pass

    monkeypatch.setattr(cli.psycopg, "connect", lambda *_a, **_kw: _FakeConn())
    monkeypatch.setattr(
        provider_admission,
        "provider_permission",
        lambda _c, code, _s: SimpleNamespace(
            level="SUSPENDED" if code == "fotmob" else "FULL",
            allows=lambda _l: code != "fotmob",
        ),
    )
    monkeypatch.setattr(
        enrichment_materialization,
        "materialize_retained_lineups",
        lambda _c, provider_code, limit: {"processed": 3, "lineups": 2, "players": 22},
    )
    monkeypatch.setattr(
        enrichment_materialization,
        "audit_lineup_materialization",
        lambda _c, provider_code=None: {"soccerway": {"total_uncontested": 923}},
    )
    rc = cli.main(
        ["--database-url", "postgresql://example/db", "materialize-enrichment", "--provider", "all"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["fotmob"]["skipped_reason"] == "DISABLED_SUSPENDED"
    assert payload["soccerway"]["lineups"] == 2


def test_materialize_lineup_payload_resolves_full_multi_digit_player_ids() -> None:
    ppm_native_ids: list[str] = []
    plp_writes: list[tuple[Any, ...]] = []

    def fake_exec(sql: str, params: Any = ()) -> _FakeResult:
        if "FROM football.player_provider_mappings" in sql:
            return _FakeResult([])
        if "INSERT INTO football.player_provider_mappings" in sql:
            ppm_native_ids.extend(params[7])
        if "INSERT INTO football.product_lineup_players" in sql:
            plp_writes.append(tuple(params))
        return _FakeResult(rowcount=1)

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    payload = {
        "homeTeam": {"starters": [{"id": 795630, "positionStringShort": "GK"}]},
        "awayTeam": {"starters": [{"id": 1387439, "positionStringShort": "FWD"}]},
    }
    res = em.materialize_lineup_payload(
        SimpleNamespace(execute=fake_exec),  # type: ignore[arg-type]
        provider_code="fotmob",
        provider_id=uuid4(),
        fixture_id=uuid4(),
        home_team_id=uuid4(),
        away_team_id=uuid4(),
        kickoff_at=now,
        payload=payload,
        observed_at=now,
        known_at=now,
        snapshot_id=uuid4(),
        checksum="chk-multi",
    )
    assert res["unresolved"] == 0
    assert ppm_native_ids == ["1387439", "795630"]
    assert len(plp_writes) == 2
    for write in plp_writes:
        assert all(pid is not None for pid in write[1])
        assert write[7] == ["RESOLVED"]
