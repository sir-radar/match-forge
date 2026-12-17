"""Unit coverage for the Resolution Center bridge, file listing and overview."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event

import pytest
from football.product import resolution_actions
from football.product import resolution_overview as overview_module
from football.product.resolution_center import data_root, execute, handle, read_view, validate_case
from football.product.resolution_data import contained, quick_resource_check
from football.product.resolution_errors import ResolutionError, classify
from football.product.resolution_guidance import case_guidance, item_summary
from psycopg import errors as pg_errors

DECISION = {"case_key": "team:one", "action": "BLOCK", "reason": "checked"}


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"case_key": "bad key"},
        {"action": "DELETE"},
        {"reason": " "},
        {"candidate": {"fixture_id": 1}},
        {"candidate": {"unknown": "x"}},
    ],
)
def test_invalid_decisions_are_400(change):
    with pytest.raises(ResolutionError) as raised:
        validate_case({**DECISION, **change})
    assert raised.value.status == 400


def test_approval_requires_explicit_versioned_request():
    for request in (
        {**DECISION},
        {**DECISION, "approved": True},
        {**DECISION, "approved": True, "request_id": "not-a-uuid"},
        {**DECISION, "approved": True, "request_id": "00000000-0000-4000-8000-000000000001"},
    ):
        with pytest.raises(ResolutionError):
            validate_case(request, applying=True)
    validate_case(
        {
            **DECISION,
            "approved": True,
            "request_id": "00000000-0000-4000-8000-000000000001",
            "evidence_version": "a" * 64,
        },
        applying=True,
    )


def test_duplicate_approval_ignores_refetch_times_and_batch_byte_total(tmp_path, monkeypatch):
    observation = {
        "observation_id": "retained-final",
        "home_score": 2,
        "last_fetched_at": "2026-11-26T12:00:00Z",
        "cache_expires_at": "2026-11-26T12:00:10Z",
        "stale_after": "2026-11-26T12:03:00Z",
    }
    proof = {"input_sha256": "retained-proof", "source_bytes_verified": 150_000}
    request = {**DECISION, "case_key": "fixture:fotmob:1", "action": "RESOLVE_DUPLICATE"}
    detail = {"decision": {"decision_id": "decision-one"}}

    monkeypatch.setattr(
        resolution_actions,
        "case_detail",
        lambda *_: {
            **detail,
            "observation": dict(observation),
            "evidence_version": str(observation),
        },
    )
    monkeypatch.setattr(
        resolution_actions,
        "qualify_action",
        lambda *_: {"status": "QUALIFIED", "proof": dict(proof)},
    )

    original = resolution_actions.preview(None, tmp_path, request)
    proof["source_bytes_verified"] = 30_000
    for field in ("last_fetched_at", "cache_expires_at", "stale_after"):
        observation[field] = "2026-11-26T13:00:00Z"
    rechecked = resolution_actions.preview(None, tmp_path, request)
    assert rechecked["evidence_version"] == original["evidence_version"]
    assert rechecked["detail"]["observation"] == observation
    assert rechecked["qualification"]["proof"]["source_bytes_verified"] == 30_000

    proof["input_sha256"] = "changed-target-proof"
    assert (
        resolution_actions.preview(None, tmp_path, request)["evidence_version"]
        != original["evidence_version"]
    )
    proof["input_sha256"] = "retained-proof"
    observation["home_score"] = 3
    assert (
        resolution_actions.preview(None, tmp_path, request)["evidence_version"]
        != original["evidence_version"]
    )


def test_resolution_worker_startup_does_not_import_forecasting() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import football.product.resolution_center; "
            "assert 'football.forecasting' not in sys.modules",
        ],
        check=True,
        timeout=30,
    )


def test_unknown_operations_and_views_are_rejected_before_queries(tmp_path):
    with pytest.raises(ResolutionError):
        execute(None, tmp_path, tmp_path, {"operation": "drop"})
    for request in (
        {"operation": "read", "view": "nope", "query": {}},
        {"operation": "read", "view": "identity", "query": {"x": 1}},
        {"x": 1},
    ):
        with pytest.raises(ResolutionError):
            read_view(None, tmp_path, tmp_path, request)
    with pytest.raises(ResolutionError):
        execute(
            None, tmp_path, tmp_path, {"operation": "apply", "request": DECISION, "actor": "anyone"}
        )


def test_handle_classifies_a_non_object_request(tmp_path):
    assert handle(tmp_path, tmp_path, ["not", "an", "object"])["code"] == "invalid_request"


def test_data_root_is_resolved_against_the_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTBALL_DATA_ROOT", "relative/data")
    assert data_root(tmp_path) == tmp_path / "relative/data"
    monkeypatch.setenv("FOOTBALL_DATA_ROOT", str(tmp_path))
    assert data_root(tmp_path / "other") == tmp_path


def test_more_failure_classes():
    for error, code in (
        (pg_errors.SerializationFailure("x"), "service_busy"),
        (pg_errors.OperationalError("x"), "database_unavailable"),
        (ResolutionError("unsupported_scope", "x", 422), "unsupported_scope"),
    ):
        assert classify(error)[0]["code"] == code


def test_contained_rejects_paths_that_leave_the_root():
    assert contained("/root", "raw/a.json") == "/root/raw/a.json"
    for value in ("", "/etc/passwd", "a/../b", "a//b", "./a", "a\\b"):
        with pytest.raises(ValueError):
            contained("/root", value)


def row(provider, path, size, revision="r1"):
    # provider, manifest, manifest_sha, identity, revision, git_sha, id, path, sha256, size
    return (provider, "manifest.json", "m", "id", revision, "g", "rid", path, "f" * 64, size)


def test_quick_check_reports_missing_resized_and_present_files(tmp_path):
    raw = tmp_path / "raw/provider=statsbomb_open_data/snapshot=r1"
    raw.mkdir(parents=True)
    (raw / "a.json").write_bytes(b"1234")
    (raw / "dir.json").mkdir()
    root = str(tmp_path)
    assert quick_resource_check(root, row("statsbomb_open_data", "a.json", 4), {}) is None
    assert (
        quick_resource_check(root, row("statsbomb_open_data", "a.json", 5), {})["reason"]
        == "REGISTERED_SIZE_MISMATCH"
    )
    assert (
        quick_resource_check(root, row("statsbomb_open_data", "dir.json", 4), {})["reason"]
        == "REGISTERED_PATH_NOT_A_REGULAR_FILE"
    )
    assert (
        quick_resource_check(root, row("statsbomb_open_data", "gone.json", 4), {})["reason"]
        == "REGISTERED_FILE_MISSING"
    )
    # Legacy registrations fall back to the manifest path, which is the resource itself.
    assert (
        quick_resource_check(root, row("other", "x", 4), {})["reason"] == "REGISTERED_FILE_MISSING"
    )


def actions(guidance):
    return {item["action"]: item for item in guidance["actions"]}


def test_native_fixture_resolution_needs_a_retained_candidate():
    ready = case_guidance(
        "fixture",
        {
            "decision": {"candidate_fixture_id": "f", "reason": "X"},
            "observation": {"source_snapshot_id": "s"},
        },
    )
    assert ready["recommended"]["action"] == "RESOLVE_DUPLICATE"
    assert actions(ready)["RESOLVE_DUPLICATE"]["options"][0]["value"] == {
        "fixture_id": "f",
        "source_snapshot_id": "s",
    }
    missing = case_guidance("fixture", {"decision": {}, "observation": None})
    assert missing["recommended"]["action"] == "REQUEST_EVIDENCE" and missing["blockers"]


def test_quarantined_fixture_explains_the_history_guard():
    guidance = case_guidance(
        "fixture_record",
        {
            "published_forecasts": 2,
            "resolutions": [{"active": True, "resolution_status": "AMBIGUOUS_QUARANTINED"}],
        },
    )
    assert "history-integrity guard" in guidance["blockers"][0]
    assert guidance["expected_impact"].startswith("2 published forecasts")
    assert case_guidance("fixture_record", {"resolutions": []})["blockers"] == []


def test_external_guidance_never_needs_internal_forecasts():
    candidate = {"effective_fixture_id": "f1", "home_team": "A", "away_team": "B"}
    one = case_guidance(
        "external_prediction",
        {"decision": {"reason": "MULTIPLE"}, "candidates": [candidate, candidate]},
    )
    assert (
        one["recommended"]["action"] == "APPROVE" and len(actions(one)["APPROVE"]["options"]) == 1
    )
    assert "Internal forecasts are not required" in one["expected_impact"]
    verified = case_guidance(
        "external_prediction",
        {"verified_association": True, "settlement": {"settlement_state": "WON"}},
    )
    assert verified["recommended"] is None and not actions(verified)["REVALIDATE"]["eligible"]
    fresh = case_guidance("external_prediction", {"decision": None, "candidates": []})
    assert fresh["recommended"]["action"] == "REVALIDATE" and fresh["auto_recoverable"]


def test_intact_files_and_parity_rechecks():
    intact = case_guidance(
        "dataset", {"verification": {"status": "PASS"}, "dependent_datasets": ["d"]}
    )
    assert (
        intact["recommended"]["action"] == "VERIFY" and not actions(intact)["RECOVER"]["eligible"]
    )
    parity = case_guidance(
        "parity",
        {
            "status": "BLOCKED",
            "reason": "COMPLETE_SCOPE_REQUIRED",
            "dependencies": ["coverage_and_quality"],
        },
    )
    assert parity["recommended"]["action"] == "RECHECK_PARITY" and parity["blockers"] == [
        "Complete scope required.",
        "Depends on: Coverage and quality.",
    ]
    isolated = case_guidance(
        "stage", {"order": 8, "environment": "ISOLATED", "rehearsal_available": True}
    )
    assert isolated["recommended"]["action"] == "REHEARSE_STAGE"


@pytest.mark.parametrize(
    ("view", "item", "step"),
    [
        ("parity", {}, "Inspect parity check"),
        ("cutover", {}, "Inspect migration blocker"),
        ("history", {}, "Show decision details"),
        ("missing", {"kind": "resource"}, "Review unavailable file"),
        (
            "external",
            {"kind": "external_prediction", "status": "NEEDS_REVIEW"},
            "Review prediction fixture",
        ),
        (
            "external",
            {"kind": "external_prediction", "status": "UNMATCHED"},
            "Re-run fixture matching",
        ),
        (
            "external",
            {"kind": "external_prediction", "status": "CONTEXTUAL_MATCH"},
            "Confirm suggested fixture",
        ),
        (
            "external",
            {"kind": "external_prediction", "status": "REVIEWED_MATCH"},
            "Check association",
        ),
        ("fixtures", {"kind": "fixture", "status": "BLOCKED"}, "Inspect history qualification"),
        (
            "fixtures",
            {"kind": "fixture", "status": "CONTRADICTORY", "case_key": "fixture:p:1"},
            "Review conflicting provider fixture",
        ),
        (
            "fixtures",
            {"kind": "fixture", "status": "REVIEW_REQUIRED", "case_key": "fixture:p:1"},
            "Review provider fixture match",
        ),
        (
            "fixtures",
            {"kind": "fixture", "status": "NEEDS_REVIEW", "case_key": "fixture_record:x"},
            "Review fixture identity",
        ),
        (
            "fixtures",
            {"kind": "fixture", "status": "AUTO_ACCEPTED", "case_key": "fixture:p:1"},
            "Check provider fixture match",
        ),
        ("history", {"source": "resolution_review_events"}, "Show decision details"),
        ("identity", {"kind": "competition", "status": "UNRESOLVED"}, "Verify competition mapping"),
        ("results", {"identity_status": "PROVISIONAL"}, "Verify fixture identity first"),
        ("results", {"identity_status": "VERIFIED", "in_progress": True}, "Recovery in progress"),
        (
            "results",
            {"identity_status": "VERIFIED", "next_check_at": "x"},
            "Waiting for next provider check",
        ),
        (
            "results",
            {"status": "AWAITING_RESCHEDULE", "recovery_reason": "OVERDUE_UNFINISHED"},
            "Inspect postponed fixture",
        ),
        (
            "results",
            {"identity_status": "VERIFIED", "routed": False},
            "No exact provider route for a manual check",
        ),
    ],
)
def test_next_steps_are_plain_language(view, item, step):
    assert item_summary(view, item)["next_step"] == step


class FakeConnection:
    def __init__(self, fail=None):
        self.fail = fail

    def execute(self, *args):
        if self.fail:
            raise self.fail
        return self

    def fetchone(self):
        return ("football.x",)

    def fetchall(self):
        return [("BLOCKED", 3)]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def fresh_last_good(monkeypatch):
    monkeypatch.setattr(overview_module, "LAST_GOOD", {})


def test_overview_keeps_a_failed_sections_last_good_counts_labelled_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(overview_module, "missing_counts", lambda connection, root: {"total": 2})
    monkeypatch.setattr(
        overview_module,
        "migration_counts",
        lambda connection, repo: {"parity": {"BLOCKED": 1}, "cutover": {"BLOCKED": 13}},
    )
    monkeypatch.setattr(overview_module, "work_counts", lambda connection: {"RUNNING": 4})
    first = overview_module.overview(lambda: FakeConnection(), tmp_path, tmp_path)
    assert first["stale"] == {} and "work" in first["sections"]
    monkeypatch.setattr(
        overview_module,
        "work_counts",
        lambda connection: (_ for _ in ()).throw(pg_errors.QueryCanceled("slow")),
    )
    second = overview_module.overview(lambda: FakeConnection(), tmp_path, tmp_path)
    assert "work" not in second["errors"]
    assert second["sections"]["work"] == first["sections"]["work"]
    assert second["stale"]["work"]["checked_at"] == first["generated_at"]
    assert second["stale"]["work"]["code"] == "timeout"


def test_overview_reports_failed_sections_without_zeroes(monkeypatch, tmp_path):
    monkeypatch.setattr(overview_module, "missing_counts", lambda connection, root: {"total": 2})
    monkeypatch.setattr(
        overview_module,
        "migration_counts",
        lambda connection, repo: {"parity": {"BLOCKED": 1}, "cutover": {"BLOCKED": 13}},
    )
    monkeypatch.setattr(
        overview_module,
        "work_counts",
        lambda connection: (_ for _ in ()).throw(pg_errors.QueryCanceled("slow")),
    )
    result = overview_module.overview(lambda: FakeConnection(), tmp_path, tmp_path)
    assert result["errors"]["work"]["code"] == "timeout"
    counts = {row["key"]: row["count"] for row in result["categories"]}
    assert counts["in_progress"] is None and counts["awaiting_evidence"] == 3
    assert result["priorities"][0]["priority"] == 1


def test_overview_returns_completed_counts_without_waiting_for_file_scan(monkeypatch, tmp_path):
    scanning = Event()
    release_scan = Event()

    def slow_scan(connection, root):
        scanning.set()
        release_scan.wait()
        return {"total": 5}

    def bounded_wait(futures, timeout):
        assert timeout == overview_module.SECTION_TIMEOUT_SECONDS
        assert scanning.wait(5)
        slow = next(future for future, name in futures.items() if name == "missing")
        done, _ = wait(set(futures) - {slow}, timeout=5)
        assert len(done) == len(futures) - 1
        return done, {slow}

    with ThreadPoolExecutor(max_workers=7) as pool:
        monkeypatch.setattr(overview_module, "OVERVIEW_EXECUTOR", pool)
        monkeypatch.setattr(overview_module, "wait", bounded_wait)
        monkeypatch.setattr(overview_module, "missing_counts", slow_scan)

        def migration_counts(connection, repo):
            return {"parity": {}, "cutover": {}}

        monkeypatch.setattr(overview_module, "migration_counts", migration_counts)
        with ThreadPoolExecutor(max_workers=1) as caller:
            request = caller.submit(overview_module.overview, FakeConnection, tmp_path, tmp_path)
            try:
                result = request.result(timeout=8)
                assert result["errors"]["missing"]["code"] == "timeout"
                assert result["errors"]["missing"]["retryable"]
                assert "missing" not in result["sections"]
                assert result["sections"]["identity"] == {"BLOCKED": 3}
                counts = {row["key"]: row["count"] for row in result["categories"]}
                assert counts["recoverable"] is None
            finally:
                release_scan.set()
        # The scan finished after the response; its answer is kept for the next read.
        pool.shutdown(wait=True)
        assert overview_module.LAST_GOOD["missing"] == ({"total": 5}, result["generated_at"])


def test_work_counts_without_resolution_tables():
    class Empty(FakeConnection):
        def fetchone(self):
            return (None,) if self.calls < 4 else (0,) * 7

        def execute(self, *args):
            self.calls = getattr(self, "calls", 0) + 1
            return self

    assert set(overview_module.work_counts(Empty()).values()) == {0}


def test_policy_match_needs_no_action_and_a_blocked_settlement_names_its_path():
    candidate = {"effective_fixture_id": "f1", "home_team": "A", "away_team": "B"}
    matched = case_guidance(
        "external_prediction",
        {
            "status": "CONTEXTUAL_MATCH",
            "decision": {"reason": "UNIQUE_SAME_DAY"},
            "candidates": [candidate],
            "settlement": {"settlement_state": "LOST", "association": "CONTEXTUAL_MATCH"},
        },
    )
    assert matched["recommended"] is None and matched["blockers"] == []
    waiting = case_guidance(
        "external_prediction",
        {
            "status": "NEEDS_REVIEW",
            "decision": {"reason": "MULTIPLE_CANDIDATES"},
            "candidates": [candidate],
            "settlement": {"settlement_state": "PENDING", "association": "FIXTURE_IDENTITY"},
        },
    )
    assert waiting["recommended"]["action"] == "APPROVE"
    assert waiting["blockers"][0].startswith("Settlement waits for: Fixture identity.")


def test_overview_priorities_are_ranked_and_history_rows_are_named():
    ranked = overview_module.priorities({"fixtures": {"REVIEW_REQUIRED": 3, "CONTRADICTORY": 1}})
    assert [item["priority"] for item in ranked] == sorted(item["priority"] for item in ranked)
    assert ranked[0]["action"] == "Review conflicting provider fixture"
    row = item_summary("history", {"source": "resolution_review_events", "provider": "fotmob"})
    assert row["name"] == "Owner decision · fotmob"


def test_overview_categories_separate_quarantined_from_needs_attention():
    cats = {
        c["key"]: c["count"]
        for c in overview_module.categories(
            {
                "identity": {"UNRESOLVED": 2, "VERIFIED": 10},
                "fixtures": {"NEEDS_REVIEW": 3, "QUARANTINED": 5160},
                "external": {"UNMATCHED": 1},
                "results": {"NEEDS_ADMIN_REVIEW": 4},
                "work": {},
                "missing": {"total": 0},
                "migration": {"cutover": {}},
                "terminal": {},
                "quarantined": {"total": 60205, "providers": ["openfootball"]},
            }
        )
    }
    assert cats["needs_attention"] == 2 + 3 + 1 + 4
    assert cats["quarantined"] == 60205


def test_operational_store_deduplicates_unchanged_review_required(monkeypatch):
    from datetime import UTC, datetime
    from uuid import UUID

    from football.product.operational_store import OperationalStoreMixin

    existing_id = UUID(int=42)

    class _FakeCursor:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class _FakeConn:
        def execute(self, sql, params=None):
            if "to_regclass" in sql:
                return _FakeCursor((True,))
            if "native_latest_mapping_decisions" in sql:
                return _FakeCursor(
                    (existing_id, "REVIEW_REQUIRED", "no exact canonical candidate", None)
                )
            raise AssertionError(f"unexpected query: {sql}")

    class _Obs:
        provider_match_id = "m1"
        observed_at = datetime(2026, 12, 16, tzinfo=UTC)

    class _Store(OperationalStoreMixin):
        def __init__(self, conn, provider_code):
            self.connection = conn
            self.provider_code = provider_code

    store = _Store(_FakeConn(), "soccerway")
    called = []
    monkeypatch.setattr(
        "football.product.operational_store.record_fixture_mapping_decision",
        lambda *args: called.append(args) or UUID(int=99),
    )
    out = store._record_mapping_decision(
        _Obs(), UUID(int=1), None, "REVIEW_REQUIRED", "no exact canonical candidate", {}
    )
    assert out == existing_id
    assert called == []


def test_remediation_dry_run_preserves_openfootball_quarantines():
    from football.product.resolution_backlog_remediation import dry_run_report

    class _FakeCur:
        def __init__(self, rows):
            self._rows = rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def execute(self, sql, params=None):
            if "to_regclass" in sql:
                return _FakeCur([(True,)])
            if "provider_admission_current" in sql:
                return _FakeCur([("openfootball",)])
            if "product_result_quarantines" in sql:
                assert params == (["openfootball"],)
                return _FakeCur([(55045,)])
            return _FakeCur([(0,)])

    report = dry_run_report(_FakeConn())
    assert report["dry_run"] is True
    assert report["suspended_providers_preserved"] == ["openfootball"]
    assert report["quarantined_result_holds_untouched"] == 55045


def test_resolution_remediation_stops_early_when_stop_triggers(monkeypatch, tmp_path):
    from football.product import resolution_backlog_remediation as rem

    class _FakeConn:
        def execute(self, *_args, **_kwargs):
            class _Cur:
                def fetchone(self):
                    return (False,)

                def fetchall(self):
                    return []

            return _Cur()

        def commit(self):
            return None

    monkeypatch.setattr(rem, "_cleanup_synthetic_providers", lambda _c: 0)
    admitted_called = False

    def fake_admit(*_args, **_kwargs):
        nonlocal admitted_called
        admitted_called = True
        return {}, True

    monkeypatch.setattr(rem, "_admit_pending_identities", fake_admit)
    calls = 0

    def stop_after_cleanup() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    state = rem.run_remediation(_FakeConn(), tmp_path, stop=stop_after_cleanup)
    assert state["completed"] is False
    assert state["synthetic_cleaned"] is True
    assert not state.get("identities_admitted")
    assert not admitted_called
