import hashlib
import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from football.product import result_recovery
from football.product.domain import stable_id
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
    _replay_api_football,
    classify,
    exhausted,
    next_check,
    operational_route,
    select_dates,
)
from football.storage.locks import IDENTITY_ADMISSION_LOCK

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
    assert classify("CORRECTION", FINAL, FINAL, None, False) == "NOT_YET_PUBLISHED"
    scheduled = ReturnedResult("SCHEDULED", None, None, "UNKNOWN")
    assert classify("CORRECTION", FINAL, FINAL, scheduled, True) == "NOT_YET_PUBLISHED"
    incomplete = ReturnedResult("FINISHED", 2, None, "REGULATION_90")
    assert classify("CORRECTION", FINAL, FINAL, incomplete, True) == "NOT_YET_PUBLISHED"
    unknown_basis = ReturnedResult("FINISHED", 2, 1, "UNKNOWN")
    assert classify("CORRECTION", FINAL, FINAL, unknown_basis, True) == "SCORE_BASIS_UNAVAILABLE"
    extra_time = ReturnedResult("FINISHED", 2, 1, "EXTRA_TIME")
    assert classify("CORRECTION", FINAL, FINAL, extra_time, True) == "SCORE_BASIS_UNAVAILABLE"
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


def test_overdue_live_results_take_recent_capacity_without_starving_older_dates() -> None:
    recent = _due(date(2026, 11, 13), None)
    stale_live = replace(_due(date(2026, 11, 12), NOW), urgent_live=True)
    historic = _due(date(2024, 1, 1), None)
    selected = select_dates([historic, stale_live, recent], 2)
    assert [day for day, _ in selected] == [stale_live.day, historic.day]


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

    # The provider permission gate finds no registered provider and lets the fetch run.
    unregistered = SimpleNamespace(fetchone=lambda: None)
    connection = SimpleNamespace(commit=lambda: None, execute=lambda *_args: unregistered)
    sync = SimpleNamespace(
        provider_code="fotmob",
        connection=connection,
        kickoff_tolerance=timedelta(minutes=30),
        pacer=SimpleNamespace(wait=lambda: None),
        _record_response=lambda *_args: uuid4(),
        _calendar_rows=lambda rows, *_args: rows,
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


def test_retained_api_football_replay_validates_bytes_and_uses_exact_fixture_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed_at = NOW - timedelta(hours=1)
    kickoff = NOW - timedelta(hours=4)
    fixture_id, competition_id, snapshot_id = (UUID(int=i) for i in range(1, 4))
    fixture = {"id": 123, "date": kickoff.isoformat(), "status": {"short": "FT"}}
    row = {
        "fixture": fixture,
        "league": {"id": 39, "season": 2026},
        "teams": {"home": {"id": 10}, "away": {"id": 20}},
        "goals": {"home": 2, "away": 1},
    }
    payload = json.dumps(
        {
            "response": [
                "not a fixture",
                {"fixture": {"id": True}},
                {**row, "fixture": {**fixture, "id": 999}},
                {**row, "fixture": {**fixture, "status": {"short": "NS"}}},
                {**row, "goals": {"home": 2, "away": None}},
                {**row, "fixture": {**fixture, "id": 124}},
                {**row, "fixture": {**fixture, "id": 125}},
                row,
            ]
        }
    ).encode()
    (tmp_path / "retained.json").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    connection = Mock()
    connection.transaction.side_effect = nullcontext
    snapshots = [
        (UUID(int=4), observed_at - timedelta(hours=2), "missing.json", digest),
        (UUID(int=5), observed_at - timedelta(hours=1), "retained.json", "0" * 64),
        (snapshot_id, observed_at, "retained.json", digest),
    ]
    proof = (fixture_id, competition_id, stable_id("season", competition_id, 2026))
    connection.execute.side_effect = [
        Mock(fetchall=Mock(return_value=rows))
        for rows in (snapshots, [], [(fixture_id, competition_id, UUID(int=6))], [proof])
    ]
    lock = Mock()
    monkeypatch.setattr(result_recovery, "acquire_locks", lock)
    sync = Mock(connection=connection, data_root=tmp_path)
    sync._store_fixtures.return_value = [row]
    sync._qualify_finished_history.return_value = 1
    counts = SyncCounts()

    _replay_api_football(sync, NOW.date(), frozenset({"123", "124", "125"}), counts)

    connection.commit.assert_called_once_with()
    connection.transaction.assert_called_once_with()
    lock.assert_called_once_with(connection, (IDENTITY_ADMISSION_LOCK,))
    date_query, remote_id_missing, wrong_season, verified = connection.execute.call_args_list
    assert date_query.args[1] == ("fixtures-2026-11-14",)
    assert [call.args[1][3] for call in (remote_id_missing, wrong_season, verified)] == [
        "124",
        "125",
        "123",
    ]
    assert verified.args[1] == (
        "39",
        "10",
        "20",
        "123",
        kickoff.isoformat(),
        observed_at,
        2,
        1,
        "FT",
        observed_at,
    )
    sync._store_fixtures.assert_called_once_with(
        [row], snapshot_id, observed_at, requested_day=NOW.date()
    )
    sync._qualify_finished_history.assert_called_once_with([row], snapshot_id, observed_at)
    assert counts.stored_observations_reconciled == counts.history_inserted == 1
    assert len(counts.failure_reasons) == 2
    assert (
        counts.failure_reasons[
            "RETAINED_REPLAY_BLOCKED: retained response checksum mismatch: retained.json"
        ]
        == 1
    )
    assert any(
        "missing.json" in reason and count == 1 for reason, count in counts.failure_reasons.items()
    )


def test_unavailable_result_is_not_scheduled_again() -> None:
    assert next_check("RESULT_UNAVAILABLE", NOW - timedelta(days=15), NOW, 1) is None


def test_statistics_recovery_enqueue_drain_and_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import zipfile
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import statistics_recovery as sr
    from football.product.fixture_statistics import PublicationSummary, SourceResource
    from football.work.storage import WorkLeaseLost

    with pytest.raises(ValueError):
        sr.RecoveryLimits(max_items=999)
    with pytest.raises(ValueError):
        sr.RecoveryLimits(live_limit=99999)

    r1 = SourceResource(
        resource_id=uuid4(),
        snapshot_id=uuid4(),
        provider_path="football-data/2526/E0.csv",
        sha256="a" * 64,
        acquired_at=NOW,
        archive=False,
    )
    r_dup = SourceResource(
        resource_id=uuid4(),
        snapshot_id=uuid4(),
        provider_path="football-data/2526/E0.csv",
        sha256="a" * 64,
        acquired_at=NOW,
        archive=False,
    )
    r_miss = SourceResource(
        resource_id=uuid4(),
        snapshot_id=uuid4(),
        provider_path="football-data/2526/E1.csv",
        sha256="b" * 64,
        acquired_at=NOW,
        archive=False,
    )
    r_badzip = SourceResource(
        resource_id=uuid4(),
        snapshot_id=uuid4(),
        provider_path="football-data/other.zip",
        sha256="c" * 64,
        acquired_at=NOW,
        archive=True,
    )
    assert sr.priority(r1) == 2025
    assert sr.priority(r_badzip) == 0

    conn = MagicMock()
    monkeypatch.setattr(sr, "statistic_resources", lambda _c: [r1, r_dup, r_miss, r_badzip])
    monkeypatch.setattr(
        sr,
        "retained_bytes",
        lambda _root, res: None if res.sha256 == "b" * 64 else b"payload",
    )
    monkeypatch.setattr(
        sr,
        "resource_members",
        lambda res, _b: (
            (_ for _ in ()).throw(zipfile.BadZipFile("bad")) if res.archive else ["E0.csv"]
        ),
    )
    registry = MagicMock()
    monkeypatch.setattr(sr, "WorkRegistry", lambda _c: registry)
    enq = sr.enqueue(conn, tmp_path)
    assert enq == {
        "resources": 4,
        "items": 2,
        "resources_without_bytes": 1,
        "unreadable": 1,
        "duplicate_content": 1,
    }

    c_ok = SimpleNamespace(work_id=uuid4(), semantic_key=sr.semantic_key(r1, "E0.csv"))
    c_lost = SimpleNamespace(work_id=uuid4(), semantic_key=sr.semantic_key(r1, "E0.csv"))
    c_bad = SimpleNamespace(work_id=uuid4(), semantic_key=sr.semantic_key(r_badzip, "*"))
    c_gone = SimpleNamespace(work_id=uuid4(), semantic_key=f"{sr.KEY_PREFIX}{'d' * 64}:x.csv")
    conn.execute.return_value.fetchall.return_value = [
        (c_ok.work_id,),
        (c_lost.work_id,),
        (c_bad.work_id,),
        (c_gone.work_id,),
    ]
    registry.claim.side_effect = [c_ok, c_lost, c_bad, c_gone, None]

    def fake_publish(
        _c: Any, _root: Path, _res: SourceResource, item: PublicationSummary, **_k: Any
    ) -> None:
        item.rows += 5

    monkeypatch.setattr(sr, "publish_resource", fake_publish)
    registry.publication.return_value.__enter__.side_effect = [
        None,
        WorkLeaseLost("lost"),
        None,
    ]
    drained = sr.drain(conn, tmp_path, sr.RecoveryLimits(max_items=5))
    assert drained["succeeded"] == 1
    assert drained["lease_lost"] == 1
    assert drained["failed"] == 2

    conn.execute.return_value.fetchall.return_value = [("COMPLETED", 3), ("FAILED", 1)]
    assert sr.backlog(conn) == {"COMPLETED": 3, "FAILED": 1}

    monkeypatch.setattr(sr, "enqueue", lambda _c, _r: {"items": 0})
    monkeypatch.setattr(sr, "drain", lambda _c, _r, _l: {"failed": 0, "retry": 0})
    monkeypatch.setattr(sr, "project_live_observations", lambda _c, limit=10: {"projected": 1})
    monkeypatch.setattr(sr, "reconcile", lambda _c, limit=10: {"reconciled": 1})
    monkeypatch.setattr(sr, "backlog", lambda _c: {})
    summary = sr.run(conn, tmp_path, sr.RecoveryLimits(live_limit=10))
    assert summary["status"] == "COMPLETED"


def test_score_refresh_excludes_fotmob_and_keeps_api_football_last_with_90_10_reserve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from football.product import cli, matchday_integrity

    monkeypatch.setenv("MATCHFORGE_FOTMOB_ENABLED", "true")
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_ENABLED", "true")
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "true")
    monkeypatch.setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "true")
    monkeypatch.setenv("API_FOOTBALL_API_KEY", "test-key")
    monkeypatch.delenv("MATCHFORGE_API_FOOTBALL_RECOVERY_RESERVE", raising=False)

    args = SimpleNamespace(
        limit=10,
        date=None,
        fixture_id=None,
        data_root=tmp_path,
        database_url="postgresql://unused",
        soccerway_route=(),
    )
    score_refresh_names = [name for name, _ in cli._recovery_steps(args, None, score_only=True)]
    full_recovery_names = [name for name, _ in cli._recovery_steps(args, None, score_only=False)]

    assert "fotmob" not in score_refresh_names
    assert "fotmob" in full_recovery_names
    assert score_refresh_names[-1] == "api_football"
    assert cli._api_football_recovery_reserve() == 10
    monkeypatch.setenv("MATCHFORGE_API_FOOTBALL_RECOVERY_RESERVE", "25")
    assert cli._api_football_recovery_reserve() == 25

    assert timedelta(minutes=30) == matchday_integrity.OBSERVATION_TOLERANCE
    assert matchday_integrity.is_awaiting_result(
        "FINISHED", NOW - timedelta(hours=5), NOW, score_missing=True
    )
    assert not matchday_integrity.is_awaiting_result(
        "FINISHED", NOW - timedelta(hours=5), NOW, score_missing=False
    )


def test_pitchapi_scoped_league_lookup_and_fallback() -> None:
    from football.product import cli

    comp_root = UUID("00000000-0000-0000-0000-000000000010")
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [("l_abc123",)]
    assert cli._pitchapi_scoped_league_id(conn, comp_root) == "l_abc123"
    conn.execute.return_value.fetchall.return_value = [("l_abc123",), ("l_def456",)]
    assert cli._pitchapi_scoped_league_id(conn, comp_root) is None
    conn.execute.return_value.fetchall.return_value = []
    assert cli._pitchapi_scoped_league_id(conn, comp_root) is None


def test_operational_sync_score_only_skips_mapping_insert_for_feed_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from football.product.operational_provider_sync import OperationalProviderSync
    from football.providers.pitchapi import PitchApiFixture

    fixture_id = UUID("00000000-0000-0000-0000-000000000021")
    snapshot_id = UUID("00000000-0000-0000-0000-000000000022")
    conn = Mock()
    sync = OperationalProviderSync(conn, tmp_path, provider_code="soccervital", score_only=True)
    monkeypatch.setattr(
        "football.product.operational_provider_sync.origin_fixture",
        lambda *_a, **_kw: (fixture_id, "api_football match ID, both team names and kickoff agree"),
    )
    monkeypatch.setattr(
        "football.product.operational_provider_sync.provider_permission",
        lambda *_a, **_kw: SimpleNamespace(allows=lambda _lvl: True),
    )
    row = PitchApiFixture(
        provider_match_id="1552257",
        provider_competition_id="eredivisie",
        provider_competition_name="Eredivisie",
        provider_home_team_id="t1",
        provider_away_team_id="t2",
        home_team_name="Twente",
        away_team_name="Sparta Rotterdam",
        kickoff_at=NOW,
        status="FINISHED",
        provider_status="FT",
        home_score=2,
        away_score=1,
        minute=None,
        added_time=None,
        period=None,
        result_score_basis="REGULATION_90",
        source_updated_at=NOW,
        observed_at=NOW,
    )
    conn.execute.return_value.fetchone.return_value = None
    assert sync._resolve_republished_fixture(row, snapshot_id) == fixture_id
    assert conn.execute.call_count == 1
    assert "SELECT 1 FROM football.match_provider_mappings" in conn.execute.call_args.args[0]
    assert sync.missing_mappings_detected == [
        {
            "provider": "soccervital",
            "provider_match_id": "1552257",
            "fixture_id": str(fixture_id),
            "reason": "feed_origin_missing_mapping",
        }
    ]


def test_operational_route_cross_targets_links_unambiguous_and_skips_ambiguous() -> None:
    from unittest.mock import patch

    from football.product.result_recovery import operational_route
    from football.providers.pitchapi import PitchApiFixture

    comp_id, home_id, away_id = "c1", "h1", "a1"
    cross_key = (comp_id, home_id, away_id)
    target_day = date(2026, 12, 18)

    def _obs(match_id: str, home_score: int, away_score: int) -> PitchApiFixture:
        return PitchApiFixture(
            provider_match_id=match_id,
            provider_competition_id=comp_id,
            provider_home_team_id=home_id,
            provider_away_team_id=away_id,
            home_team_name="Home FC",
            away_team_name="Away FC",
            kickoff_at=NOW,
            status="FINISHED",
            provider_status="FT",
            home_score=home_score,
            away_score=away_score,
            minute=None,
            added_time=None,
            period=None,
            result_score_basis="REGULATION_90",
            source_updated_at=NOW,
            observed_at=NOW,
        )

    sync = Mock(provider_code="soccerway", kickoff_tolerance=timedelta(hours=2))
    sync.connection = Mock()
    sync._record_response.return_value = UUID(int=99)
    sync._calendar_rows.side_effect = lambda rows, *_args: list(rows)
    sync._ingest_observations.return_value = None

    with patch("football.product.result_recovery.require_provider_permission"):
        # Unambiguous single match -> indexed by cross:c1:h1:a1
        route = operational_route(
            sync,
            lambda _d: Mock(),
            lambda _r: [_obs("m-unique", 2, 1)],
            cross_targets={target_day: {cross_key}},
        )
        returned, _snap = route.acquire(target_day, frozenset({"cross:c1:h1:a1"}), SyncCounts())
        assert "cross:c1:h1:a1" in returned
        assert returned["cross:c1:h1:a1"].home == 2
        assert returned["cross:c1:h1:a1"].away == 1

        # Ambiguous two matches for same (comp, home, away) on same day -> skipped!
        route_amb = operational_route(
            sync,
            lambda _d: Mock(),
            lambda _r: [_obs("m-1", 1, 0), _obs("m-2", 0, 1)],
            cross_targets={target_day: {cross_key}},
        )
        returned_amb, _snap_amb = route_amb.acquire(
            target_day, frozenset({"cross:c1:h1:a1"}), SyncCounts()
        )
        assert "cross:c1:h1:a1" not in returned_amb
        assert "m-1" not in returned_amb
        assert "m-2" not in returned_amb


def test_run_recovery_merges_cross_due_and_records_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    from football.product.result_recovery import RecoveryRequest, RecoveryRoute

    fid = UUID(int=555)
    target_day = date(2026, 12, 18)
    cross_fixture = DueFixture(
        fixture_id=fid,
        provider_match_id="",
        day=target_day,
        kickoff_at=NOW - timedelta(hours=3),
        purpose="RECOVERY",
        attempts=0,
        previous_outcome=None,
        last_checked_at=None,
        cross_key=("c1", "h1", "a1"),
    )
    requested_keys: list[frozenset[str]] = []

    def _acquire(_day: date, needed: frozenset[str], _counts: SyncCounts):
        requested_keys.append(needed)
        return (
            {
                "cross:c1:h1:a1": ReturnedResult("FINISHED", 3, 0, "REGULATION_90"),
            },
            UUID(int=77),
        )

    before_state = {fid: CanonicalResult("SCHEDULED", None, None, "UNKNOWN", True)}
    after_state = {fid: CanonicalResult("FINISHED", 3, 0, "REGULATION_90", False)}
    monkeypatch.setattr(result_recovery, "require_provider_permission", lambda *_: None)
    monkeypatch.setattr(result_recovery, "due_fixtures", lambda *_: [])
    monkeypatch.setattr(result_recovery, "discover_unmapped_fixtures", lambda *_: [])
    monkeypatch.setattr(result_recovery, "provider_cooldown", lambda *_: None)
    monkeypatch.setattr(result_recovery, "_claim_date", lambda *_: datetime.now(UTC))
    monkeypatch.setattr(result_recovery, "_release_date", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        result_recovery, "_store_state", lambda *_a, outcome="RECOVERED", **_kw: outcome
    )
    monkeypatch.setattr(
        result_recovery,
        "_canonical",
        lambda _c, _f, lock_for_state=False: after_state if lock_for_state else before_state,
    )
    monkeypatch.setattr(result_recovery, "_finish_scoped", lambda *_: None)

    route = RecoveryRoute(
        provider="soccerway",
        connection=Mock(),
        pace=lambda: None,
        acquire=_acquire,
        replay=Mock(side_effect=AssertionError("replay should not be called with empty match id")),
        cross_due=(cross_fixture,),
    )
    request = RecoveryRequest(
        limit=10,
        window=(NOW - timedelta(days=1), NOW),
        fixture_ids=(fid,),
    )
    report = result_recovery.run_recovery(route, request)
    assert requested_keys == [frozenset({"cross:c1:h1:a1"})]
    assert report["selected_dates"] == 1
    assert report["recovered"] == 1
    assert report["fixtures"] == {str(fid): "RECOVERED"}


def test_soccerway_precheck_includes_cross_due_fixtures() -> None:
    from unittest.mock import patch

    from football.product.result_recovery import RecoveryRequest
    from football.product.soccerway_recovery import _precheck_soccerway_score_refresh, _Run

    fid = UUID(int=777)
    target_day = date(2026, 12, 18)
    cross_fixture = DueFixture(
        fixture_id=fid,
        provider_match_id="",
        day=target_day,
        kickoff_at=NOW - timedelta(hours=3),
        purpose="RECOVERY",
        attempts=0,
        previous_outcome=None,
        last_checked_at=None,
        cross_key=("sw_c1", "sw_h1", "sw_a1"),
    )
    sync = Mock(connection=Mock(), kickoff_tolerance=timedelta(hours=2))
    run = _Run(sync, Mock(), SyncCounts(), {}, set(), {}, {}, score_only=True)
    request = RecoveryRequest(limit=10, window=(NOW - timedelta(days=1), NOW), fixture_ids=(fid,))

    with (
        patch("football.product.result_recovery.due_fixtures", return_value=[]),
        patch("football.product.result_recovery.discover_unmapped_fixtures", return_value=[]),
        patch(
            "football.product.soccerway_recovery.trusted_cross_provider_due_fixtures",
            return_value=([cross_fixture], {target_day: {("sw_c1", "sw_h1", "sw_a1")}}),
        ),
    ):
        empty_summary, window_days, cross_due, cross_targets = _precheck_soccerway_score_refresh(
            sync,
            run,
            request,
            None,
            score_only=True,
            scoped_ids=(fid,),
            routes=(),
        )
    assert empty_summary is None
    assert window_days == frozenset({target_day})
    assert cross_due == [cross_fixture]
    assert cross_targets == {target_day: {("sw_c1", "sw_h1", "sw_a1")}}
