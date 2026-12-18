from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from scripts.release_operation_worker import Worker


class _FakeConnection:
    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def commit(self) -> None:
        return None


def test_canonical_identity_consolidation_serializes_batch_id_uuid(
    tmp_path: Path, monkeypatch: object
) -> None:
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
