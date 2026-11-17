from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from football.product.operational_support import SyncCounts
from football.product.result_recovery import (
    IDENTITY_CONFLICT,
    IDENTITY_CONFLICT_BLOCKED,
    CanonicalResult,
    DueFixture,
    RecoveryReport,
    ReturnedResult,
    _Acquisition,
    _disposition,
    classify,
    exhausted,
    next_check,
    operational_route,
    select_dates,
)

NOW = datetime(2026, 11, 14, 12, tzinfo=UTC)
SCHEDULED = CanonicalResult("SCHEDULED", None, None, "UNKNOWN", True)
FINAL = CanonicalResult("FINISHED", 2, 1, "REGULATION_90", False)


@pytest.mark.parametrize(
    ("before", "after", "returned", "fetched", "outcome"),
    [
        (SCHEDULED, FINAL, ReturnedResult("FINISHED", 2, 1, "REGULATION_90"), True, "RECOVERED"),
        # Extra time and shootouts are recovered results, not regulation-time history.
        (
            SCHEDULED,
            CanonicalResult("FINISHED", 1, 1, "PENALTY_SHOOTOUT", False),
            ReturnedResult("FINISHED", 1, 1, "PENALTY_SHOOTOUT"),
            True,
            "RECOVERED",
        ),
        # Retained evidence resolved it before any request.
        (SCHEDULED, FINAL, None, False, "RECOVERED"),
        # A successful request that did not contain the fixture.
        (SCHEDULED, SCHEDULED, None, True, "NOT_RETURNED"),
        (SCHEDULED, SCHEDULED, ReturnedResult("LIVE", 1, 0, "UNKNOWN"), True, "NOT_YET_PUBLISHED"),
        (
            SCHEDULED,
            SCHEDULED,
            ReturnedResult("POSTPONED", None, None, "UNKNOWN"),
            True,
            "NOT_YET_PUBLISHED",
        ),
        # The provider has a final score that identity checks did not accept.
        (
            SCHEDULED,
            SCHEDULED,
            ReturnedResult("FINISHED", 2, 1, "REGULATION_90"),
            True,
            "IDENTITY_UNRESOLVED",
        ),
    ],
)
def test_recovery_outcomes_distinguish_acquisition_from_recovery(
    before: CanonicalResult,
    after: CanonicalResult,
    returned: ReturnedResult | None,
    fetched: bool,
    outcome: str,
) -> None:
    assert classify("RECOVERY", before, after, returned, fetched) == outcome


def test_score_without_duration_is_not_guessed_or_reported_as_recovered() -> None:
    unknown = CanonicalResult("FINISHED", 2, 1, "UNKNOWN", True)
    assert (
        classify("RECOVERY", unknown, unknown, ReturnedResult("FINISHED", 2, 1, "UNKNOWN"), True)
        == "SCORE_BASIS_UNAVAILABLE"
    )
    assert (
        classify("RECOVERY", unknown, unknown, ReturnedResult("FINISHED", 3, 1, "UNKNOWN"), True)
        == "RESULT_CONFLICT"
    )
    unqualified = CanonicalResult("FINISHED", 2, 1, "REGULATION_90", True)
    assert classify("RECOVERY", unqualified, unqualified, None, True) == "QUALIFICATION_FAILED"


def test_identity_refusal_is_not_reported_as_score_qualification_failure() -> None:
    fixture = _due(NOW.date(), None)
    refusal = "IDENTITY_UNRESOLVED: retained evidence did not resolve to one verified fixture"
    acquired = _Acquisition(replay_declined={fixture.provider_match_id: refusal})
    detail = "provider FINISHED 1-0 REGULATION_90"

    assert _disposition(acquired, fixture, "QUALIFICATION_FAILED", detail) == (
        "IDENTITY_UNRESOLVED",
        f"{refusal}; {detail}",
        None,
    )
    assert _disposition(acquired, fixture, "RESULT_CONFLICT", detail)[0] == "RESULT_CONFLICT"
    assert _disposition(acquired, fixture, "RECOVERED", detail) == ("RECOVERED", detail, None)


def test_correction_outcomes() -> None:
    corrected = CanonicalResult("FINISHED", 2, 2, "REGULATION_90", False)
    same = ReturnedResult("FINISHED", 2, 1, "REGULATION_90")
    assert classify("CORRECTION", FINAL, corrected, same, True) == "CORRECTED"
    assert classify("CORRECTION", FINAL, FINAL, same, True) == "VERIFIED_UNCHANGED"
    assert classify("CORRECTION", FINAL, FINAL, None, True) == "NOT_RETURNED"
    # A differing provider score the source-ordering rules rejected stays visible.
    differs = ReturnedResult("FINISHED", 0, 0, "REGULATION_90")
    assert classify("CORRECTION", FINAL, FINAL, differs, True) == "RESULT_CONFLICT"
    annulled = CanonicalResult("CANCELLED", None, None, "UNKNOWN", False)
    assert classify("CORRECTION", FINAL, annulled, None, True) == "CORRECTED"


def test_backoff_is_short_for_recent_results_and_never_abandons_old_ones() -> None:
    recent = NOW - timedelta(hours=5)
    assert next_check("NOT_RETURNED", recent, NOW, 1) == NOW + timedelta(minutes=15)
    assert next_check("NOT_RETURNED", recent, NOW, 10) == NOW + timedelta(hours=2)
    old = NOW - timedelta(days=400)
    assert next_check("NOT_YET_PUBLISHED", old, NOW, 1) == NOW + timedelta(days=2)
    assert next_check("NOT_YET_PUBLISHED", old, NOW, 50) == NOW + timedelta(days=7)
    assert next_check("PROVIDER_UNAVAILABLE", old, NOW, 1) == NOW + timedelta(minutes=5)
    assert next_check("PROVIDER_UNAVAILABLE", old, NOW, 9) == NOW + timedelta(hours=1)
    until = NOW + timedelta(hours=3)
    assert next_check("PROVIDER_RATE_LIMITED", old, NOW, 1, until=until) == until
    assert next_check("RESULT_CONFLICT", old, NOW, 1) == NOW + timedelta(days=7)


def test_correction_checks_follow_a_finite_schedule() -> None:
    kickoff = NOW - timedelta(hours=30)
    assert next_check("RECOVERED", kickoff, NOW, 1) == kickoff + timedelta(days=7)
    assert next_check("VERIFIED_UNCHANGED", kickoff, kickoff + timedelta(days=8), 1) == (
        kickoff + timedelta(days=28)
    )
    assert next_check("VERIFIED_UNCHANGED", kickoff, kickoff + timedelta(days=29), 1) is None
    assert next_check("SCORE_BASIS_UNAVAILABLE", NOW - timedelta(days=90), NOW, 1) is None


def _due(day: date, checked: datetime | None) -> DueFixture:
    kickoff = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=15)
    return DueFixture(uuid4(), str(uuid4()), day, kickoff, "RECOVERY", 0, None, checked)


def test_date_selection_reserves_recent_capacity_and_moves_the_backlog() -> None:
    backlog = [_due(date(2024, 1, 1) + timedelta(days=n), None) for n in range(40)]
    recent = _due(date(2026, 11, 13), NOW - timedelta(minutes=1))
    selected = [day for day, _ in select_dates([*backlog, recent], 4)]
    # Half the capacity goes to the newest dates, half to the longest-waiting ones.
    assert selected == [recent.day, date(2024, 2, 9), date(2024, 1, 1), date(2024, 1, 2)]

    # A single-date run serves whatever has waited longest.
    assert [day for day, _ in select_dates([*backlog, recent], 1)] == [date(2024, 1, 1)]

    # Repeated runs eventually reach every backlog date: no starvation.
    checked: dict[date, datetime] = {}
    clock = NOW
    seen: set[date] = set()
    for _ in range(40):
        clock += timedelta(minutes=10)
        fixtures = [replace_checked(f, checked.get(f.day)) for f in backlog] + [recent]
        for day, _ in select_dates(fixtures, 4):
            checked[day] = clock
            seen.add(day)
    assert {f.day for f in backlog} <= seen


def replace_checked(fixture: DueFixture, checked: datetime | None) -> DueFixture:
    return DueFixture(
        fixture.fixture_id,
        fixture.provider_match_id,
        fixture.day,
        fixture.kickoff_at,
        fixture.purpose,
        fixture.attempts,
        fixture.previous_outcome,
        checked,
    )


def test_report_counts_domain_outcomes_not_fetched_resources() -> None:
    report = RecoveryReport()
    report.counts.successful_requests = 3
    report.counts.fetched = 120
    fixture = _due(date(2026, 11, 1), None)
    report.record(fixture, "NOT_RETURNED")
    summary = report.to_dict(include_fixtures=True)
    assert summary["recovered"] == 0 and summary["unresolved"] == 1
    assert summary["status"] == "COMPLETED"
    assert summary["fixtures"] == {str(fixture.fixture_id): "NOT_RETURNED"}


def _route_whose_ingestion_fails(reasons: list[str]) -> Any:
    """An operational route whose observation owner records the given failures."""

    def ingest(rows: Any, _snapshot: Any, counts: SyncCounts, *, create_missing: bool) -> None:
        assert not create_missing and rows
        for reason in reasons:
            counts.failed += 1
            counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1

    connection = SimpleNamespace(commit=lambda: None)
    sync = SimpleNamespace(
        provider_code="fotmob",
        connection=connection,
        kickoff_tolerance=timedelta(minutes=30),
        pacer=SimpleNamespace(wait=lambda: None),
        _record_response=lambda *_args: uuid4(),
        _ingest_observations=ingest,
    )
    row = SimpleNamespace(
        provider_match_id="1", status="FINISHED", home_score=2, away_score=0,
        result_score_basis="REGULATION_90",
    )  # fmt: skip
    fetch: Any = lambda _day: object()  # noqa: E731
    normalize: Any = lambda _response: [row]  # noqa: E731
    return operational_route(cast(Any, sync), fetch, normalize)


def test_identity_guard_refusal_is_a_disposition_not_a_run_failure() -> None:
    counts = SyncCounts()
    route = _route_whose_ingestion_fails([IDENTITY_CONFLICT, IDENTITY_CONFLICT])
    returned, _snapshot = route.acquire(date(2026, 11, 4), frozenset({"1"}), counts)
    assert returned["1"].status == "FINISHED"
    assert counts.failed == 0
    assert counts.failure_reasons == {IDENTITY_CONFLICT_BLOCKED: 2}


def test_other_ingestion_errors_still_fail_the_run() -> None:
    counts = SyncCounts()
    route = _route_whose_ingestion_fails(["deadlock detected", IDENTITY_CONFLICT])
    route.acquire(date(2026, 11, 4), frozenset({"1"}), counts)
    assert counts.failed == 1
    assert counts.failure_reasons == {"deadlock detected": 1, IDENTITY_CONFLICT_BLOCKED: 1}


@pytest.mark.parametrize(
    ("outcome", "purpose", "age", "detail", "stored"),
    [
        # Inside the horizon every outcome keeps its own schedule.
        ("NOT_RETURNED", "RECOVERY", timedelta(days=13, hours=23), None, "NOT_RETURNED"),
        ("NOT_RETURNED", "RECOVERY", timedelta(days=14), None, "RESULT_UNAVAILABLE"),
        ("NOT_YET_PUBLISHED", "RECOVERY", timedelta(days=20), "x", "RESULT_UNAVAILABLE"),
        (
            "PROVIDER_UNAVAILABLE",
            "RECOVERY",
            timedelta(days=15),
            "OUTSIDE_PROVIDER_DATE_WINDOW: plan",
            "RESULT_UNAVAILABLE",
        ),
        # A transient failure never ends recovery: an outage must not hide a result.
        ("PROVIDER_UNAVAILABLE", "RECOVERY", timedelta(days=30), "timeout", "PROVIDER_UNAVAILABLE"),
        ("PROVIDER_RATE_LIMITED", "RECOVERY", timedelta(days=30), None, "PROVIDER_RATE_LIMITED"),
        # Review still sees the cause of a conflict or an identity refusal.
        ("RESULT_CONFLICT", "RECOVERY", timedelta(days=30), None, "RESULT_CONFLICT"),
        ("IDENTITY_UNRESOLVED", "RECOVERY", timedelta(days=30), None, "IDENTITY_UNRESOLVED"),
        # Finished results keep their correction schedule.
        ("NOT_RETURNED", "CORRECTION", timedelta(days=20), None, "NOT_RETURNED"),
    ],
)
def test_recovery_stops_at_the_horizon_only_for_missing_finals(
    outcome: str, purpose: str, age: timedelta, detail: str | None, stored: str
) -> None:
    result, kept = exhausted(outcome, purpose, NOW - age, NOW, detail)
    assert result == stored
    if stored == "RESULT_UNAVAILABLE":
        # The last provider answer stays visible to the operator.
        assert kept is not None and kept.startswith(outcome)
    else:
        assert kept == detail


def test_unavailable_result_is_not_scheduled_again() -> None:
    assert next_check("RESULT_UNAVAILABLE", NOW - timedelta(days=15), NOW, 1) is None
