from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from football.product.soccervital_event_repair import (
    _fix_penalty_payload,
    _semantic_sha256,
    capture_initial_inventory,
    verify_post_repair_state,
)


def test_fix_penalty_payload_updates_only_misclassified_penalty_goals() -> None:
    payload = {
        "events": [
            {
                "id": "soccervital:1",
                "provider_event_id": "1",
                "type": "GOAL",
                "player_name": "Mattia Zaccagni (Penalty)",
                "penalty": False,
                "own_goal": False,
                "minute": 12,
                "team_side": "HOME",
            },
            {
                "id": "soccervital:2",
                "provider_event_id": "2",
                "type": "GOAL",
                "player_name": "J. Spencer",
                "penalty": False,
                "own_goal": False,
                "minute": 30,
                "team_side": "AWAY",
            },
            {
                "id": "soccervital:3",
                "provider_event_id": "3",
                "type": "MISSED_PENALTY",
                "player_name": "R. Kane (Penalty)",
                "penalty": True,
                "missed_penalty": True,
                "own_goal": False,
                "minute": 55,
                "team_side": "HOME",
            },
            {
                "id": "soccervital:4",
                "provider_event_id": "4",
                "type": "GOAL",
                "player_name": "B. Jones (og)",
                "penalty": False,
                "own_goal": True,
                "minute": 70,
                "team_side": "HOME",
            },
            {
                "id": "soccervital:5",
                "provider_event_id": "5",
                "type": "GOAL",
                "player_name": "Sam Lee (pen.)",
                "penalty": False,
                "own_goal": False,
                "minute": 88,
                "team_side": "AWAY",
            },
        ]
    }
    fixed, changed = _fix_penalty_payload(payload)
    assert changed == 2
    assert fixed["events"][0]["penalty"] is True
    assert fixed["events"][0]["id"] == "soccervital:1"
    assert fixed["events"][0]["player_name"] == "Mattia Zaccagni (Penalty)"
    assert fixed["events"][1]["penalty"] is False
    assert fixed["events"][2]["type"] == "MISSED_PENALTY"
    assert fixed["events"][3]["own_goal"] is True
    assert fixed["events"][3]["penalty"] is False
    assert fixed["events"][4]["penalty"] is True

    # Idempotent on second pass.
    fixed_again, changed_again = _fix_penalty_payload(fixed)
    assert changed_again == 0
    assert fixed_again == fixed


def test_semantic_sha256_changes_when_penalty_flag_changes() -> None:
    before = {"events": [{"id": "soccervital:1", "type": "GOAL", "penalty": False}]}
    after = {"events": [{"id": "soccervital:1", "type": "GOAL", "penalty": True}]}
    d1 = _semantic_sha256("12345", before, "a" * 64)
    d2 = _semantic_sha256("12345", after, "a" * 64)
    assert len(d1) == 64
    assert len(d2) == 64
    assert d1 != d2


class _FakeResult:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _FakeConn:
    def __init__(self, rows: list[tuple[object, ...] | None]) -> None:
        self._rows = list(rows)

    def execute(self, _sql: str, _params: object = None) -> _FakeResult:
        return _FakeResult(self._rows.pop(0) if self._rows else None)


def test_capture_initial_inventory_returns_baseline_and_safeguards() -> None:
    conn = object()
    with (
        patch(
            "football.product.soccervital_event_repair.preview_association_repair",
            return_value={"eligible_unique_auto_accepted_matches": 583},
        ),
        patch(
            "football.product.soccervital_event_repair.preview_penalty_repair",
            return_value={"affected_rows": 568},
        ),
        patch(
            "football.product.soccervital_event_repair._safeguard_counts",
            return_value={
                "review_required_linked": 2,
                "no_decision_linked": 0,
                "multi_fixture_links": 0,
                "orphan_linked_observations": 0,
            },
        ),
    ):
        inv = capture_initial_inventory(conn)
    assert inv["associations"]["eligible_unique_auto_accepted_matches"] == 583
    assert inv["penalties"]["affected_rows"] == 568
    assert inv["review_required_linked_before"] == 2
    assert inv["no_decision_linked_before"] == 0
    assert inv["multi_fixture_links_before"] == 0


def test_verify_post_repair_state_handles_pass_pending_and_fail() -> None:
    now = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)
    cutoff = now - timedelta(minutes=5)
    initial = {
        "associations": {"disagreeing_existing_associations": 0},
        "review_required_linked_before": 0,
        "no_decision_linked_before": 0,
    }
    clean_assoc = {
        "total_candidate_matches": 546,
        "eligible_unique_auto_accepted_matches": 0,
        "eligible_observations_to_update": 0,
        "conflicting_multiple_mappings": 0,
        "missing_canonical_fixtures": 0,
        "disagreeing_existing_associations": 0,
        "review_required_preserved": 538,
        "no_decision_preserved": 8,
    }
    clean_admin = {
        "last_event_fetch_at": now.isoformat().replace("+00:00", "Z"),
        "matches_with_events": 1204,
        "matches_empty": 305,
        "total_events": 13634,
        "linked_matches": 963,
        "unlinked_matches": 546,
        "awaiting_review_matches": 538,
        "awaiting_repair_matches": 0,
        "served_matches": 900,
        "shadowed_matches": 63,
    }
    good_telemetry = {
        "matches_requested": 10,
        "events_returned": 25,
        "resources_inserted": 5,
        "resources_updated": 5,
    }

    with (
        patch(
            "football.product.soccervital_event_repair.preview_association_repair",
            return_value=clean_assoc,
        ),
        patch(
            "football.product.soccervital_event_repair.preview_penalty_repair",
            return_value={"affected_rows": 0},
        ),
        patch(
            "football.product.soccervital_event_repair._safeguard_counts",
            return_value={
                "review_required_linked": 0,
                "no_decision_linked": 0,
                "multi_fixture_links": 0,
                "orphan_linked_observations": 0,
            },
        ),
        patch(
            "football.product.soccervital_event_repair.query_admin_event_health",
            return_value=clean_admin,
        ),
    ):
        # PASS when telemetry run is present.
        ok = verify_post_repair_state(
            _FakeConn([("run-1", "SOCCERVITAL_LIVE", now, good_telemetry)]),
            initial_inventory=initial,
            telemetry_cutoff=cutoff,
            now=now,
        )
        assert ok["status"] == "PASS"
        assert all(c["status"] == "PASS" for c in ok["checks"].values())

        # PENDING_TELEMETRY when no run yet within grace window.
        pending = verify_post_repair_state(
            _FakeConn([None]),
            initial_inventory=initial,
            telemetry_cutoff=cutoff,
            now=now,
        )
        assert pending["status"] == "PENDING_TELEMETRY"
        assert pending["checks"]["event_telemetry_populated"]["status"] == "PENDING_TELEMETRY"

        # FAIL when no run after grace window expires.
        expired = verify_post_repair_state(
            _FakeConn([None]),
            initial_inventory=initial,
            telemetry_cutoff=now - timedelta(minutes=30),
            now=now,
        )
        assert expired["status"] == "FAIL"
        assert expired["checks"]["event_telemetry_populated"]["status"] == "FAIL"

        # FAIL when run exists without event_telemetry.
        missing_tel = verify_post_repair_state(
            _FakeConn([("run-2", "SOCCERVITAL_LIVE", now, None)]),
            initial_inventory=initial,
            telemetry_cutoff=cutoff,
            now=now,
        )
        assert missing_tel["status"] == "FAIL"
        assert missing_tel["checks"]["event_telemetry_populated"]["status"] == "FAIL"
