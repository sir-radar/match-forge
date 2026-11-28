"""Restoring contradictions that a same-pass admission review masked (#605 follow-up).

The migration's own Up SQL runs with its reviewed list replaced by this test's
decision IDs, so the re-checks it applies on the operating database are the ones
proven here.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from psycopg import Connection

from tests.integration.test_operational_provider_sync import (
    connection,
    seed_reviewed_operational_fixture,
)

__all__ = ["connection"]

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "infrastructure/migrations/20261128204921_restore_masked_contradictions.sql"
)
SEASON_REVIEW = "provider season label unavailable"
CONTRADICTION = "verified team_provider_mappings contradicts exact-name candidate"


def _restore(connection: Connection[Any], items: list[tuple[UUID, UUID, UUID]]) -> int:
    up = MIGRATION.read_text().split("-- +goose Up", 1)[1].split("-- +goose Down", 1)[0]
    head, rest = up.split("-- masked-contradictions:begin", 1)
    _, tail = rest.split("-- masked-contradictions:end", 1)
    rows = ",".join(f"('{mask}','{hidden}','{mapping}')" for mask, hidden, mapping in items)
    before = _count(connection)
    connection.execute(f"{head}INSERT INTO masked_contradictions VALUES {rows};{tail}")
    connection.execute("DROP TABLE masked_contradictions")
    return _count(connection) - before


def _count(connection: Connection[Any]) -> int:
    return connection.execute(
        "SELECT count(*) FROM football.product_provider_mapping_decisions"
    ).fetchone()[0]


def _latest(connection: Connection[Any], native: str) -> tuple[Any, ...]:
    return connection.execute(
        """SELECT decision_id,disposition,reason,candidate_fixture_id,evidence,observed_at,
                  source_snapshot_id
             FROM football.product_provider_mapping_decisions
            WHERE provider_code='pitchapi' AND provider_match_id=%s
            ORDER BY observed_at DESC,decision_id DESC LIMIT 1""",
        (native,),
    ).fetchone()


def test_masked_contradiction_is_restored_as_latest_without_changing_history(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, _, snapshot_id, live, _, acquired = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    mapping_id = connection.execute(
        """SELECT mapping.id FROM football.match_provider_mappings mapping
             JOIN football.providers provider ON provider.id=mapping.provider_id
            WHERE provider.code='pitchapi' AND mapping.provider_match_id=%s
              AND mapping.valid_to IS NULL""",
        (live.provider_match_id,),
    ).fetchone()[0]

    def masked_pass(minutes: int) -> tuple[UUID, UUID]:
        # The pre-#605 order: the contradiction, then the unreachable admission review.
        row = replace(live, observed_at=acquired + timedelta(minutes=minutes))
        hidden = sync._record_mapping_decision(
            row, snapshot_id, fixture_id, "CONTRADICTORY", CONTRADICTION, {"pass": minutes}
        )
        mask = sync._record_mapping_decision(
            row,
            snapshot_id,
            None,
            "REVIEW_REQUIRED",
            SEASON_REVIEW,
            {"reason_code": "PROVIDER_SEASON_UNAVAILABLE", "pass": minutes},
        )
        return mask, hidden

    earlier_mask, earlier_hidden = masked_pass(5)
    mask, hidden = masked_pass(10)
    assert _latest(connection, live.provider_match_id)[:3] == (
        mask,
        "REVIEW_REQUIRED",
        SEASON_REVIEW,
    )
    history = connection.execute(
        """SELECT to_jsonb(d) FROM football.product_provider_mapping_decisions d
           ORDER BY decision_id"""
    ).fetchall()

    # The cited mapping is not the native's active binding: skipped.
    assert _restore(connection, [(mask, hidden, uuid4())]) == 0
    # The first masking review is no longer the latest decision: skipped.
    inserted = _restore(
        connection, [(earlier_mask, earlier_hidden, mapping_id), (mask, hidden, mapping_id)]
    )

    assert inserted == 1
    restored = _latest(connection, live.provider_match_id)
    assert restored[0] not in {mask, hidden}
    assert restored[1:4] == ("CONTRADICTORY", CONTRADICTION, fixture_id)
    assert restored[4] == {
        "pass": 10,
        "correction": "masked_contradiction_restore_v1",
        "restores_decision_id": str(hidden),
        "supersedes_decision_id": str(mask),
        "superseded_reason": SEASON_REVIEW,
    }
    assert restored[5:] == (acquired + timedelta(minutes=10), snapshot_id)
    # Every earlier decision is unchanged; the correction only appends.
    assert (
        connection.execute(
            """SELECT to_jsonb(d) FROM football.product_provider_mapping_decisions d
               WHERE decision_id<>%s ORDER BY decision_id""",
            (restored[0],),
        ).fetchall()
        == history
    )
    # Running it again inserts nothing.
    assert _restore(connection, [(mask, hidden, mapping_id)]) == 0


def test_a_review_that_is_not_preceded_by_its_contradiction_is_left_alone(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, _, snapshot_id, live, _, acquired = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    mapping_id = connection.execute(
        """SELECT mapping.id FROM football.match_provider_mappings mapping
             JOIN football.providers provider ON provider.id=mapping.provider_id
            WHERE provider.code='pitchapi' AND mapping.provider_match_id=%s
              AND mapping.valid_to IS NULL""",
        (live.provider_match_id,),
    ).fetchone()[0]
    earlier = replace(live, observed_at=acquired + timedelta(minutes=5))
    later = replace(live, observed_at=acquired + timedelta(minutes=10))
    hidden = sync._record_mapping_decision(
        earlier, snapshot_id, fixture_id, "CONTRADICTORY", CONTRADICTION, {}
    )
    review = sync._record_mapping_decision(
        later, snapshot_id, None, "REVIEW_REQUIRED", SEASON_REVIEW, {}
    )

    # A contradiction from another observation is not hidden by this review.
    assert _restore(connection, [(review, hidden, mapping_id)]) == 0
    assert _latest(connection, live.provider_match_id)[:3] == (
        review,
        "REVIEW_REQUIRED",
        SEASON_REVIEW,
    )
