"""R12: the overview's latest-decision probe is served by the covering index, unsorted."""

from __future__ import annotations

import json
import os
from typing import Any

import psycopg
from football.product import resolution_cases, resolution_overview

PROBE = """
SELECT provider_code,provider_match_id,disposition,reason,candidate_fixture_id,
       source_snapshot_id,decision_id,observed_at
FROM football.product_provider_mapping_decisions
WHERE created_at<=transaction_timestamp() AND (provider_code,provider_match_id)>('a','1')
ORDER BY provider_code,provider_match_id,observed_at DESC,decision_id DESC LIMIT 1
"""


def _nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [plan, *(n for child in plan.get("Plans", []) for n in _nodes(child))]


def test_latest_decision_probe_uses_the_covering_index_without_sorting() -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute("SET LOCAL enable_seqscan=off")
        (raw,) = c.execute("EXPLAIN (FORMAT JSON) " + PROBE).fetchone() or (None,)
        nodes = _nodes((raw if isinstance(raw, list) else json.loads(raw))[0]["Plan"])
        assert any(n.get("Index Name") == "product_provider_mapping_latest_idx" for n in nodes)
        assert not any("Sort" in n["Node Type"] for n in nodes)
        counts = resolution_overview.status_counts(c, resolution_cases.fixture_cases(c))
        assert isinstance(counts, dict)
