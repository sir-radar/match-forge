"""G0: the frozen V3 dependency graph (#575) stays complete, acyclic and honest about status."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROGRAMME = json.loads((ROOT / "config/v3-programme.json").read_text())
ROWS = {row["id"]: row for row in PROGRAMME["rows"]}


def _ancestors(row_id: str) -> set[str]:
    seen: set[str] = set()
    stack = list(ROWS[row_id]["inputs"])
    while stack:
        current = stack.pop()
        if current not in seen:
            seen.add(current)
            stack.extend(ROWS[current]["inputs"])
    return seen


def test_graph_has_all_phases_gates_and_receipts_and_is_acyclic() -> None:
    kinds = [row["kind"] for row in ROWS.values()]
    assert (kinds.count("phase"), kinds.count("gate"), kinds.count("receipt")) == (35, 5, 2)
    for row_id, row in ROWS.items():
        assert set(row["inputs"]) <= set(ROWS), row_id
        assert row_id not in _ancestors(row_id), f"cycle through {row_id}"


def test_binding_sequencing_rules_from_issue_575() -> None:
    assert "R05" not in _ancestors("R06_MIN")
    assert "R15" not in _ancestors("R14")
    assert not {"M11", "M16", "G3"} & _ancestors("R16")
    assert not {"M04", "M05"} & _ancestors("M09")
    assert {"R11", "M15", "G1"} <= _ancestors("M10_PRE")


def test_completed_rows_cite_evidence_and_verification_and_wait_for_inputs() -> None:
    for row_id, row in ROWS.items():
        assert row["status"] in PROGRAMME["statuses"], row_id
        if row["status"] in {"DONE", "PASS", "PASS_WITH_WARNINGS"}:
            assert row["evidence"] and row["verification"], row_id
            for path in row["evidence"] + [v.split("::")[0] for v in row["verification"]]:
                assert (ROOT / path).exists(), f"{row_id}: {path}"
            for upstream in row["inputs"]:
                assert ROWS[upstream]["status"] in {"DONE", "PASS", "PASS_WITH_WARNINGS"}, row_id
