from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts.release_operation_worker import Block, Worker


class _FakeConnection:
    def __init__(self) -> None:
        self.autocommit = False

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def commit(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class _Summary:
    batch_id: object
    entity_type: str
    candidates_total: int
    consolidated: int
    skipped_already_done: int
    skipped_conflict: int
    failed: int
    total_references_transferred: int
    failures: tuple[dict[str, str], ...]
    pending_remaining: int = 0


def test_canonical_identity_consolidation_serializes_batch_id_uuid(
    tmp_path: Path, monkeypatch: object
) -> None:
    batch_team = uuid4()
    batch_comp = uuid4()
    fake_module = SimpleNamespace(
        run_canonical_consolidation=lambda _db, **_kw: {
            "teams": _Summary(batch_team, "TEAM", 1, 1, 0, 0, 0, 5, (), 10),
            "competitions": _Summary(batch_comp, "COMPETITION", 0, 0, 0, 0, 0, 0, (), 0),
        }
    )
    fake_opta = SimpleNamespace(reconcile_opta_identities=lambda _db: None)
    monkeypatch.setitem(sys.modules, "football.product.canonical_consolidation", fake_module)
    monkeypatch.setitem(sys.modules, "football.product.opta_power_rankings_sync", fake_opta)

    worker = Worker.__new__(Worker)
    worker.directory = tmp_path
    worker.environment = {"DATABASE_URL": "postgresql://unused"}
    saved: list[dict[str, object]] = []
    worker.connect = lambda **_kw: _FakeConnection()  # type: ignore[method-assign]
    worker.save = lambda _key, progress: saved.append(progress)  # type: ignore[method-assign]

    done = worker.canonical_identity_consolidation(
        {"id": "canonical-identity-consolidation-test"},
        {},
        {"sha": "deadbeef"},
    )
    assert done is False
    report_path = tmp_path / "operation-evidence" / "canonical-identity-consolidation-test" / "report.json"
    loaded = json.loads(report_path.read_text(encoding="utf-8"))
    assert loaded["teams"]["batch_id"] == str(batch_team)
    assert loaded["competitions"]["batch_id"] == str(batch_comp)
    assert saved and saved[-1]["teams_consolidated"] == 1


def test_canonical_identity_consolidation_accumulates_and_completes_with_opta(
    tmp_path: Path, monkeypatch: object
) -> None:
    opta_calls: list[bool] = []
    fake_module = SimpleNamespace(
        run_canonical_consolidation=lambda _db, **_kw: {
            "teams": _Summary(uuid4(), "TEAM", 2, 2, 0, 0, 0, 8, (), 0),
            "competitions": _Summary(uuid4(), "COMPETITION", 1, 1, 0, 0, 0, 3, (), 0),
        }
    )
    fake_opta = SimpleNamespace(
        reconcile_opta_identities=lambda _db: opta_calls.append(True) or {"reconciled": 1}
    )
    monkeypatch.setitem(sys.modules, "football.product.canonical_consolidation", fake_module)
    monkeypatch.setitem(sys.modules, "football.product.opta_power_rankings_sync", fake_opta)

    worker = Worker.__new__(Worker)
    worker.directory = tmp_path
    worker.environment = {"DATABASE_URL": "postgresql://unused"}
    completed: list[str] = []
    worker.connect = lambda **_kw: _FakeConnection()  # type: ignore[method-assign]
    worker.save = lambda _key, _progress: None  # type: ignore[method-assign]
    worker.complete = lambda _key, _progress, _running, msg: completed.append(msg) or True  # type: ignore[method-assign]

    progress: dict[str, object] = {"teams_consolidated": 64, "competitions_consolidated": 0}
    done = worker.canonical_identity_consolidation(
        {"id": "canonical-identity-consolidation-test"},
        progress,
        {"sha": "deadbeef"},
    )
    assert done is True
    assert opta_calls == [True]
    assert progress["teams_consolidated"] == 66
    assert progress["competitions_consolidated"] == 1
    assert completed and "66 teams, 1 competitions deleted." in completed[0]


def test_canonical_identity_consolidation_blocks_on_failure_without_completing(
    tmp_path: Path, monkeypatch: object
) -> None:
    fake_module = SimpleNamespace(
        run_canonical_consolidation=lambda _db, **_kw: {
            "teams": _Summary(uuid4(), "TEAM", 1, 0, 0, 0, 1, 0, ({"id": "x"},), 1),
            "competitions": _Summary(uuid4(), "COMPETITION", 0, 0, 0, 0, 0, 0, (), 0),
        }
    )
    fake_opta = SimpleNamespace(reconcile_opta_identities=lambda _db: None)
    monkeypatch.setitem(sys.modules, "football.product.canonical_consolidation", fake_module)
    monkeypatch.setitem(sys.modules, "football.product.opta_power_rankings_sync", fake_opta)

    worker = Worker.__new__(Worker)
    worker.directory = tmp_path
    worker.environment = {"DATABASE_URL": "postgresql://unused"}
    saved: list[dict[str, object]] = []
    worker.connect = lambda **_kw: _FakeConnection()  # type: ignore[method-assign]
    worker.save = lambda _key, p: saved.append(dict(p))  # type: ignore[method-assign]

    with pytest.raises(Block, match="encountered failures"):
        worker.canonical_identity_consolidation(
            {"id": "canonical-identity-consolidation-test"},
            {},
            {"sha": "deadbeef"},
        )
    assert saved


def test_recover_standings_batch_sets_autocommit_and_accumulates(
    tmp_path: Path, monkeypatch: object
) -> None:
    conns: list[_FakeConnection] = []

    def _connect(**_kw: object) -> _FakeConnection:
        c = _FakeConnection()
        conns.append(c)
        return c

    roots: list[Path] = []

    def _recover(_db: object, *, data_root: Path, **_kw: object) -> dict[str, object]:
        roots.append(data_root)
        return next(batches)

    batches = iter(
        [
            {"planned": 2, "attempted": 2, "recovered": 1, "rejected": 1, "failed": 0, "by_provider": {"soccerway": 1}, "results": []},
            {"planned": 0, "attempted": 0, "recovered": 0, "rejected": 0, "failed": 0, "by_provider": {}, "results": []},
        ]
    )
    monkeypatch.setitem(
        sys.modules,
        "football.product.api_football",
        SimpleNamespace(ApiFootballClient=object, PostgresApiFootballBudget=object),
    )
    monkeypatch.setitem(
        sys.modules,
        "football.product.football_data_org",
        SimpleNamespace(FootballDataOrgClient=object),
    )
    monkeypatch.setitem(
        sys.modules,
        "football.product.provider_admission",
        SimpleNamespace(
            ProviderSuspendedError=RuntimeError,
            require_provider_permission=lambda _db, _p: None,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "football.product.soccerway_standings",
        SimpleNamespace(recover_standings=_recover),
    )
    monkeypatch.setitem(
        sys.modules,
        "football.providers.soccerway",
        SimpleNamespace(SoccerwayClient=lambda _src: object()),
    )
    monkeypatch.setitem(
        sys.modules,
        "football.providers.sources.soccerway",
        SimpleNamespace(SoccerwaySource=lambda: object()),
    )

    worker = Worker.__new__(Worker)
    worker.directory = tmp_path / ".local/release-agent"
    worker.agent = SimpleNamespace(config=SimpleNamespace(workspace=tmp_path))
    worker.now = lambda: datetime.now(UTC)
    worker.environment = {"DATABASE_URL": "postgresql://unused"}
    worker.connect = _connect  # type: ignore[method-assign]
    worker.save = lambda _key, _p: None  # type: ignore[method-assign]
    worker.complete = lambda _key, _p, _r, _msg: True  # type: ignore[method-assign]

    progress: dict[str, object] = {}
    assert worker.recover_standings_batch({"id": "standings-test"}, progress, {"sha": "abc"}) is False
    assert conns[0].autocommit is True
    assert worker.recover_standings_batch({"id": "standings-test"}, progress, {"sha": "abc"}) is True
    # Registered originals go to the shared store, never the release folder the worker runs in.
    assert roots == [tmp_path / ".local/football-data"] * 2
    assert progress["totals"] == {
        "batches": 2,
        "attempted": 2,
        "recovered": 1,
        "rejected": 1,
        "failed": 0,
    }
