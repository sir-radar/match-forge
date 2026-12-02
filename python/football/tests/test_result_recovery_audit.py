from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from football.product.result_recovery_audit import (
    PATHS,
    Evidence,
    Twin,
    Unresolved,
    classify,
    fixture_record,
    summarize,
)

KICKOFF = datetime(2026, 11, 8, 20, tzinfo=UTC)
COMPETITION = uuid4()
OUTSIDE = "OUTSIDE_PROVIDER_DATE_WINDOW: Free plans do not have access to this date"


def fixture(**changes: Any) -> Unresolved:
    base = Unresolved(
        fixture_id=uuid4(),
        kickoff_at=KICKOFF,
        status="SCHEDULED",
        identity_status="VERIFIED",
        recovery_reason="OVERDUE_UNFINISHED",
        competition_id=COMPETITION,
        competition="Primera División",
        country="Peru",
        home_team_id=uuid4(),
        away_team_id=uuid4(),
        home_name="Sport Boys",
        away_name="UTC Cajamarca",
        served=True,
        mappings=[{"provider": "api_football", "provider_match_id": "1", "exact": True}],
        states=[],
        latest=None,
        final=None,
    )
    return replace(base, **changes)


def evidence(provider: str = "fotmob", basis: str = "REGULATION_90", **changes: Any) -> Evidence:
    base = Evidence(provider, "9", "FINISHED", 1, 0, basis, KICKOFF, KICKOFF, uuid4())
    return replace(base, **changes)


def twin(**changes: Any) -> Twin:
    base = Twin(
        uuid4(),
        COMPETITION,
        "Sport Boys",
        "UTC Cajamarca",
        KICKOFF,
        "FINISHED",
        0,
        0,
        "VERIFIED",
        False,
    )
    return replace(base, **changes)


def state(
    outcome: str, detail: str | None = None, provider: str = "api_football"
) -> dict[str, Any]:
    return {"provider": provider, "outcome": outcome, "detail": detail}


@pytest.mark.parametrize(
    ("changes", "path"),
    [
        ({"status": "POSTPONED"}, "NOT_PLAYED_POSTPONED"),
        ({"twins": [twin()]}, "DUPLICATE_OF_FINISHED_FIXTURE"),
        # A twin in another competition, or not finished, is not this match's result.
        ({"twins": [twin(competition_id=uuid4())]}, "AWAITING_FIRST_CHECK"),
        ({"twins": [twin(status="SCHEDULED", home=None, away=None)]}, "AWAITING_FIRST_CHECK"),
        # A twin at the kickoff the fixture's own provider now reports.
        (
            {
                "twins": [twin(kickoff_at=KICKOFF - timedelta(days=1))],
                "final": evidence(kickoff_at=KICKOFF - timedelta(days=1)),
            },
            "DUPLICATE_OF_FINISHED_FIXTURE",
        ),
        ({"final": evidence()}, "RETAINED_FINAL_REPLAYABLE"),
        ({"final": evidence(basis="UNKNOWN")}, "RETAINED_FINAL_BASIS_UNKNOWN"),
        (
            {"final": evidence(kickoff_at=KICKOFF - timedelta(days=1))},
            "RETAINED_FINAL_KICKOFF_MOVED",
        ),
        (
            {"final": evidence(), "identity_status": "PROVISIONAL"},
            "RETAINED_FINAL_IDENTITY_BLOCKED",
        ),
        (
            {"final": evidence(), "states": [state("IDENTITY_UNRESOLVED", provider="fotmob")]},
            "RETAINED_FINAL_IDENTITY_BLOCKED",
        ),
        (
            {
                "final": evidence(),
                "states": [
                    state("QUALIFICATION_FAILED", "IDENTITY_UNRESOLVED: declined final", "fotmob")
                ],
            },
            "RETAINED_FINAL_IDENTITY_BLOCKED",
        ),
        (
            {"final": evidence(), "states": [state("IDENTITY_UNRESOLVED", provider="pitchapi")]},
            "RETAINED_FINAL_REPLAYABLE",
        ),
        (
            {
                "final": evidence(),
                "states": [
                    state("IDENTITY_UNRESOLVED", provider="fotmob")
                    | {"last_checked_at": (KICKOFF - timedelta(days=1)).isoformat()}
                ],
            },
            "RETAINED_FINAL_REPLAYABLE",
        ),
        ({"alternates": [evidence()]}, "ALTERNATE_PROVIDER_EVIDENCE"),
        # Another provider's final without a stated duration proves nothing.
        ({"alternates": [evidence(basis="UNKNOWN")]}, "AWAITING_FIRST_CHECK"),
        ({"states": [state("RESULT_CONFLICT")]}, "RESULT_CONFLICT"),
        ({"identity_status": "PROVISIONAL"}, "IDENTITY_NOT_VERIFIED"),
        ({"mappings": []}, "NO_RECOVERY_ROUTE"),
        (
            {
                "mappings": [
                    {"provider": "football_data_org", "provider_match_id": "1", "exact": True}
                ]
            },
            "NO_RECOVERY_ROUTE",
        ),
        ({"states": [state("PROVIDER_UNAVAILABLE", OUTSIDE)]}, "PROVIDER_WINDOW_EXPIRED"),
        (
            {"states": [state("RESULT_UNAVAILABLE", f"PROVIDER_UNAVAILABLE: {OUTSIDE}")]},
            "PROVIDER_WINDOW_EXPIRED",
        ),
        # A transient failure is still active recovery, not a provider restriction.
        (
            {"states": [state("PROVIDER_UNAVAILABLE", "PROVIDER_REQUEST_FAILED")]},
            "AUTOMATIC_RECOVERY_ACTIVE",
        ),
        ({"states": [state("NOT_YET_PUBLISHED")]}, "AUTOMATIC_RECOVERY_ACTIVE"),
        ({}, "AWAITING_FIRST_CHECK"),
    ],
)
def test_each_unresolved_fixture_gets_one_evidence_backed_path(
    changes: dict[str, Any], path: str
) -> None:
    assert classify(fixture(**changes)) == path


def test_window_expiry_needs_every_routed_provider_to_be_outside_its_window() -> None:
    mappings = [
        {"provider": "api_football", "provider_match_id": "1", "exact": True},
        {"provider": "fotmob", "provider_match_id": "2", "exact": True},
    ]
    states = [state("PROVIDER_UNAVAILABLE", OUTSIDE)]
    assert classify(fixture(mappings=mappings, states=states)) == "AUTOMATIC_RECOVERY_ACTIVE"
    states.append(state("NOT_RETURNED", provider="fotmob"))
    assert classify(fixture(mappings=mappings, states=states)) == "AUTOMATIC_RECOVERY_ACTIVE"


def test_names_discover_but_inexact_mappings_do_not_route() -> None:
    inexact = [{"provider": "api_football", "provider_match_id": "1", "exact": False}]
    assert classify(fixture(mappings=inexact)) == "NO_RECOVERY_ROUTE"
    # Accents and suffixes normalize; a different team does not.
    assert classify(fixture(twins=[twin(home_name="Sport Boys FC")])) == (
        "DUPLICATE_OF_FINISHED_FIXTURE"
    )
    assert classify(fixture(twins=[twin(home_name="Sporting Cristal")])) == "AWAITING_FIRST_CHECK"


def test_summary_separates_total_from_recoverable_and_groups_by_local_date() -> None:
    rows = [
        fixture(status="POSTPONED"),
        fixture(states=[state("PROVIDER_UNAVAILABLE", OUTSIDE)]),
        fixture(alternates=[evidence()]),
        fixture(states=[state("NOT_YET_PUBLISHED")], kickoff_at=KICKOFF + timedelta(hours=3)),
    ]
    records = [fixture_record(row, classify(row)) for row in rows]
    summary = summarize(records, ZoneInfo("Africa/Lagos"))
    assert summary["unresolved"] == 4
    assert summary["recoverable_automatically"] == 1
    assert summary["recoverable_after_identity_review_with_evidence"] == 1
    # 23:00 UTC on the 8th is the 9th in Lagos.
    assert summary["by_local_date"] == {
        "2026-11-08": {"NOT_PLAYED": 1, "PROVIDER_RESTRICTED": 1, "IDENTITY_BLOCKED": 1},
        "2026-11-09": {"RECOVERABLE": 1},
    }
    assert {record["next_action"] for record in records} <= {a for _, a in PATHS.values()}
