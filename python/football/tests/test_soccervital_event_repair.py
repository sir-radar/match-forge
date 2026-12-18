from football.product.soccervital_event_repair import (
    _fix_penalty_payload,
    _semantic_sha256,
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
