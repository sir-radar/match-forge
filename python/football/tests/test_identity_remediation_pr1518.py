"""Regression tests for PR #1518 remediation (Phases 1, 2, and 3)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from football.identity.resolver import IdentityResolver
from football.product import (
    external_fixture_reconciliation,
    external_match_recovery,
    external_prediction_association,
    fixture_lineage,
    fixture_reconciliation,
    fixture_reschedule,
    fixture_same_day,
    fixture_same_event,
)
from football.product.external_prediction_matching import SourcePrediction


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def fetchall(self) -> list[Any]:
        return list(self._rows)

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def __iter__(self) -> Any:
        return iter(self._rows)


class _FakeTx:
    def __enter__(self) -> _FakeTx:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


class _RecordingConnection:
    def __init__(self, responses: list[list[Any]] | None = None) -> None:
        self.queries: list[tuple[str, Any]] = []
        self._responses = list(responses or [])

    def transaction(self) -> _FakeTx:
        return _FakeTx()

    def cursor(self, **_kwargs: Any) -> _RecordingConnection:
        return self

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        self.queries.append((query, params))
        rows = self._responses.pop(0) if self._responses else []
        return _FakeResult(rows)


def test_eligible_duplicate_clusters_never_split_large_clusters() -> None:
    large_cluster = [str(uuid4()) for _ in range(10)]
    other_cluster = [str(uuid4()) for _ in range(3)]
    preview = {
        "duplicates": [
            {"classification": "AUTO_ELIGIBLE", "fixtures": large_cluster},
            {"classification": "AUTO_ELIGIBLE", "fixtures": list(reversed(large_cluster))},
            {"classification": "NEEDS_REVIEW", "fixtures": [str(uuid4()), str(uuid4())]},
            {"classification": "AUTO_ELIGIBLE", "fixtures": other_cluster},
        ],
        "cases": [],
    }
    clusters = external_fixture_reconciliation._eligible_duplicate_clusters(preview)
    assert len(clusters) == 2
    assert len(clusters[0]) == 10
    assert len(clusters[1]) == 3


def test_apply_batch_reads_resolved_and_raises_on_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[UUID], bool]] = []
    c1 = [str(uuid4()), str(uuid4())]
    c2 = [str(uuid4()), str(uuid4())]
    preview = {
        "duplicates": [
            {"classification": "AUTO_ELIGIBLE", "fixtures": c1},
            {"classification": "AUTO_ELIGIBLE", "fixtures": c2},
        ],
        "cases": [],
    }

    def fake_resolve(
        _conn: Any, fixture_ids: list[UUID], *, authorize_worker_publication: bool = False
    ) -> dict[str, Any]:
        calls.append((fixture_ids, authorize_worker_publication))
        if len(calls) == 1:
            return {"resolved": 1, "failures": []}
        return {"resolved": 0, "failures": [{"stage": "candidates", "reason": "DB_ERROR"}]}

    monkeypatch.setattr(external_fixture_reconciliation, "resolve_fixtures", fake_resolve)
    conn = _RecordingConnection()
    with pytest.raises(external_fixture_reconciliation.DuplicateReconciliationError) as exc:
        external_fixture_reconciliation.apply_batch(conn, datetime.now(UTC), preview)  # type: ignore[arg-type]
    assert exc.value.resolved == 1
    assert len(exc.value.failures) == 1
    assert all(auth is True for _ids, auth in calls)
    # Must NOT have run a separate empty authorize_worker_publication transaction beforehand.
    assert not any("authorize_worker_publication" in q for q, _ in conn.queries)


def test_apply_batch_success_counts_resolved_and_confirmed_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c1 = [str(uuid4()) for _ in range(9)]
    preview = {
        "duplicates": [{"classification": "AUTO_ELIGIBLE", "fixtures": c1}],
        "cases": [],
    }
    monkeypatch.setattr(
        external_fixture_reconciliation,
        "resolve_fixtures",
        lambda _conn, ids, *, authorize_worker_publication=False: {
            "resolved": 1 if authorize_worker_publication and len(ids) == 9 else 0,
            "failures": [],
        },
    )
    conn = _RecordingConnection(responses=[[(c1[0],)]])
    result = external_fixture_reconciliation.apply_batch(conn, datetime.now(UTC), preview)  # type: ignore[arg-type]
    assert result["duplicate_resolutions"] == 1
    assert result["duplicate_failures"] == []

    members = external_fixture_reconciliation.confirmed_duplicate_members(
        conn,
        [preview],
        datetime.now(UTC),  # type: ignore[arg-type]
    )
    assert members == [c1[0]]
    query_sql, params = conn.queries[-1]
    assert "FixtureCrossKickoffV1" in query_sql
    assert "ProductFixtureSameDayV1" in params[1]
    assert "ReassignedMappingOrphanV1" in params[1]


def test_crosswalk_representative_prefers_live_and_finished_and_newer_over_uuid() -> None:
    small_uuid = UUID("00000000-0000-0000-0000-000000000001")
    large_uuid = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    t_old = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    t_new = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
    comp = uuid4()

    # Reported reproduction: older SCHEDULED with smaller UUID must NOT beat newer LIVE.
    chosen_live = fixture_reconciliation._crosswalk_representative(
        (small_uuid, large_uuid, comp, t_old, "SCHEDULED", t_old, "LIVE", t_new, False)
    )
    assert chosen_live == large_uuid

    # FINISHED with larger UUID beats SCHEDULED with smaller UUID.
    chosen_fin = fixture_reconciliation._crosswalk_representative(
        (small_uuid, large_uuid, comp, t_old, "SCHEDULED", t_new, "FINISHED", t_old, False)
    )
    assert chosen_fin == large_uuid

    # POSTPONED must NOT be treated as final over FINISHED.
    chosen_fin_over_post = fixture_reconciliation._crosswalk_representative(
        (small_uuid, large_uuid, comp, t_old, "POSTPONED", t_new, "FINISHED", t_old, False)
    )
    assert chosen_fin_over_post == large_uuid

    # Equal status: newer updated_at beats older updated_at even with larger UUID.
    chosen_newer = fixture_reconciliation._crosswalk_representative(
        (small_uuid, large_uuid, comp, t_old, "SCHEDULED", t_old, "SCHEDULED", t_new, False)
    )
    assert chosen_newer == large_uuid

    # Missing timestamp + equal status falls back deterministically to UUID.
    chosen_missing_ts = fixture_reconciliation._crosswalk_representative(
        (small_uuid, large_uuid, comp, t_old, "SCHEDULED", None, "SCHEDULED", None, False)
    )
    assert chosen_missing_ts == small_uuid


def test_same_day_representative_ignores_forecast_volume_for_provider_count() -> None:
    comp = uuid4()
    kickoff = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    small_uuid = UUID("00000000-0000-0000-0000-000000000001")
    large_uuid = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")

    with_forecasts_fewer_providers = fixture_same_day.Copy(
        fixture_id=small_uuid,
        competition_id=comp,
        kickoff=kickoff,
        status="SCHEDULED",
        score=(None, None),
        verified=True,
        forecasts=True,
        predictions=False,
        result_conflict=False,
        elsewhere=0,
        provider_count=1,
    )
    no_forecasts_more_providers = fixture_same_day.Copy(
        fixture_id=large_uuid,
        competition_id=comp,
        kickoff=kickoff,
        status="SCHEDULED",
        score=(None, None),
        verified=True,
        forecasts=False,
        predictions=False,
        result_conflict=False,
        elsewhere=0,
        provider_count=3,
    )
    chosen = fixture_same_day.representative(
        [with_forecasts_fewer_providers, no_forecasts_more_providers]
    )
    assert chosen.fixture_id == large_uuid


def test_survivor_core_rank_and_served_sql_are_consolidated() -> None:
    member = fixture_same_event.Member(
        fixture_id=uuid4(),
        competition_id=uuid4(),
        competition="Premier League",
        kickoff_at=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
        home_team_id=uuid4(),
        home="Arsenal",
        away_team_id=uuid4(),
        away="Chelsea",
        status="FINISHED",
        home_score=2,
        away_score=1,
        result_score_basis="FINAL",
        identity_status="VERIFIED",
        resolution_status=None,
        resolution_version=None,
        representative_fixture_id=None,
        has_history=True,
        reversed=False,
        kickoff_precision="EXACT",
        providers=("soccerway",),
        round_name="Round 1",
    )
    assert (
        fixture_same_event.survivor_core_rank(member, True)
        == fixture_lineage.canonical_survivor_rank(
            final=True,
            has_history=True,
            verified=True,
            holds_predictions=member.holds_predictions,
            single_owned_predictions=True,
            fixture_id=member.fixture_id,
        )[:4]
    )
    assert "fixture_identity_resolutions" in fixture_same_day.SERVED
    assert "product_result_quarantines" in fixture_same_day.SERVED
    assert "fixture_identity_resolutions" in fixture_reschedule._SERVED
    assert "product_result_quarantines" in fixture_reschedule._SERVED


@pytest.mark.parametrize(
    ("override", "expected_remapped"),
    [
        ({"native_contradicted": True}, False),
        ({"conflicting_evidence": True}, False),
        ({"status": "POSTPONED"}, False),
        ({"status": "CANCELLED"}, False),
        ({"status": "ABANDONED"}, False),
        ({"reversed": True}, False),
        ({"identity_status": "PROVISIONAL"}, False),
        ({"days_offset": 8}, False),
        ({"days_offset": 0}, False),
        (
            {
                "country": "Egypt",
                "geographic_scope": "Egypt",
                "source_comp": "England: Premier League",
                "cand_comp": "England: Premier League",
            },
            False,
        ),
        ({"hold": True}, False),
        ({"effective_status": "MATCHED"}, False),
        ({"prior": (date(2026, 12, 5), "operator:alice")}, False),
        ({"days_offset": 7}, True),
        ({"days_offset": 1}, True),
    ],
)
def test_auto_remap_date_mismatch_safety_and_null_kickoff(
    monkeypatch: pytest.MonkeyPatch, override: dict[str, Any], expected_remapped: bool
) -> None:
    base_date = date(2026, 12, 1)
    days_offset = override.get("days_offset", 2)
    cand_kickoff = datetime.combine(
        base_date + timedelta(days=days_offset), datetime.min.time(), tzinfo=UTC
    ).replace(hour=15)

    # Responses inside _auto_remap_unambiguous_date_mismatch transaction:
    # 1) eff status query, 2) prior date correction query, 3+) insert + enqueue
    eff_row = [("MATCHED", uuid4())] if override.get("effective_status") == "MATCHED" else []
    prior_row = [override["prior"]] if "prior" in override else []
    conn = _RecordingConnection(responses=[eff_row, prior_row, [], []])

    monkeypatch.setattr(
        external_match_recovery,
        "contextual_refresh_hold",
        lambda _conn, _pid: bool(override.get("hold", False)),
    )
    admission = external_match_recovery._Admission.__new__(external_match_recovery._Admission)
    admission.connection = conn  # type: ignore[assignment]

    source = SourcePrediction(
        source_code="r2bet",
        prediction_date=base_date,
        competition=override.get("source_comp", "Premier League"),
        home_team="Arsenal",
        away_team="Chelsea",
        conflicting_evidence=bool(override.get("conflicting_evidence", False)),
        native_contradicted=bool(override.get("native_contradicted", False)),
    )
    candidate = {
        "fixture_id": uuid4(),
        "kickoff_at": cand_kickoff,
        "competition": override.get("cand_comp", "Premier League"),
        "reversed": bool(override.get("reversed", False)),
        "identity_status": override.get("identity_status", "VERIFIED"),
        "status": override.get("status", "SCHEDULED"),
        "country": override.get("country", "England"),
        "geographic_scope": override.get("geographic_scope", "England"),
        "competition_root": uuid4(),
    }

    outcome = admission._auto_remap_unambiguous_date_mismatch(uuid4(), source, [candidate])
    if expected_remapped:
        assert outcome is not None
        assert outcome.cause == "AUTO_DATE_MISMATCH_REMAPPED"
        insert_calls = [
            q
            for q, _ in conn.queries
            if "INSERT INTO football.external_prediction_date_corrections" in q
        ]
        assert len(insert_calls) == 1
        assert "NULL, NULL, 'AUTO_DATE_MISMATCH_REMAPPED'" in insert_calls[0]
    else:
        assert outcome is None


def test_identity_resolver_active_canonical_alias_rows_filters_validity_scope_and_category() -> (
    None
):
    t1 = uuid4()
    t2 = uuid4()
    comp = uuid4()
    conn = _RecordingConnection(
        responses=[
            [
                (t1, "Global Alias", "global alias", "", "GLOBAL", None, "", "Arsenal"),
                (t2, "Comp Alias", "comp alias", "", "COMPETITION", comp, "", "Chelsea"),
                (t1, "Women Alias", "women alias", "England", "COUNTRY", None, "WOMEN", "Arsenal"),
                (t1, "Country Alias", "country alias", "England", "COUNTRY", None, "", "Arsenal"),
            ]
        ]
    )
    rows = IdentityResolver(conn).active_canonical_alias_rows(  # type: ignore[arg-type]
        as_of=date(2026, 12, 17), country="England"
    )
    # Competition-scoped excluded by default; WOMEN category excluded for senior men's "Arsenal".
    assert [(tid, nname) for tid, _a, nname, _c in rows] == [
        (t1, "global alias"),
        (t1, "country alias"),
    ]
    sql, params = conn.queries[0]
    assert "a.valid_from IS NULL OR a.valid_from <= %s" in sql
    assert "a.valid_to IS NULL OR a.valid_to >= %s" in sql
    assert "a.scope <> 'UNSCOPED'" in sql
    assert params == (date(2026, 12, 17), date(2026, 12, 17))


def test_load_known_team_index_does_not_leak_alias_country(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t1 = uuid4()

    class _FakeResolver:
        def __init__(self, _conn: Any) -> None:
            pass

        def active_canonical_alias_rows(self) -> list[tuple[UUID, str, str, str]]:
            return [(t1, "Alias Name", "alias name", "France")]

        def active_canonical_alias_entries(self) -> list[dict[str, Any]]:
            return []

    class _FakeCursor:
        connection = object()

        def execute(self, _sql: str) -> _FakeResult:
            return _FakeResult(
                [{"team_id": t1, "name": "Arsenal", "country": "England", "catalogued": True}]
            )

    monkeypatch.setattr(external_prediction_association, "IdentityResolver", _FakeResolver)
    index = external_prediction_association.load_known_team_index(_FakeCursor())  # type: ignore[arg-type]
    assert index.countries[t1] == frozenset({"england"})
    assert "france" not in index.countries[t1]
