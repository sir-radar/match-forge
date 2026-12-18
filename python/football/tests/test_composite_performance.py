"""Tests for Composite League Performance Score (LPS) methodology."""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from football.product.composite_performance import (
    COMPOSITE_METHODOLOGY_VERSION,
    COMPOSITE_MIN_1X2_FIXTURES,
    COMPOSITE_MIN_HP_FIXTURES,
    COMPOSITE_PRIOR_STRENGTH_K,
    COMPOSITE_WEIGHT_1X2,
    COMPOSITE_WEIGHT_HP,
    CompositeLeagueInput,
    CompositePriors,
    compute_adjusted_rate,
    compute_composite_performance,
    compute_fixture_hp_score,
    compute_global_priors,
    settlement_selection_score,
)
from football.product.fixture_attribution import fixture_attribution
from football.product.high_probability_settlement import (
    _refresh_fixture_summary,
    backfill_high_probability_fixture_summaries,
)


def test_central_constants_match_contract() -> None:
    assert COMPOSITE_METHODOLOGY_VERSION == "composite-lps-v1"
    assert COMPOSITE_WEIGHT_1X2 == 0.30
    assert COMPOSITE_WEIGHT_HP == 0.70
    assert math.isclose(COMPOSITE_WEIGHT_1X2 + COMPOSITE_WEIGHT_HP, 1.0)
    assert COMPOSITE_PRIOR_STRENGTH_K == 20.0
    assert COMPOSITE_MIN_1X2_FIXTURES == 20
    assert COMPOSITE_MIN_HP_FIXTURES == 20


def test_settlement_selection_score_semantics() -> None:
    assert settlement_selection_score("WON", "WIN") == 1.0
    assert settlement_selection_score("WON", "") == 1.0
    assert settlement_selection_score("WON", "HALF_WON") == 0.75
    assert settlement_selection_score("LOST", "HALF_LOST") == 0.25
    assert settlement_selection_score("LOST", "LOSS") == 0.0
    assert settlement_selection_score("LOST", "") == 0.0
    assert settlement_selection_score("VOID", "PUSH") is None
    assert settlement_selection_score("VOID", "MATCH_VOID") is None
    assert settlement_selection_score("PENDING", "PENDING_RESULT") is None


def test_fixture_balanced_hp_score_excludes_void_and_pending() -> None:
    score, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("WON", "WIN"),
            ("WON", "WIN"),
            ("WON", "WIN"),
            ("LOST", "LOSS"),
            ("VOID", "MATCH_VOID"),
            ("PENDING", "PENDING_RESULT"),
        ]
    )
    assert score is not None
    assert math.isclose(score, 0.75)
    assert (won, lost, void, pending) == (3, 1, 1, 1)


def test_fixture_balanced_hp_score_handles_partial_outcomes() -> None:
    score, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("WON", "HALF_WON"),
            ("LOST", "HALF_LOST"),
        ]
    )
    assert score is not None
    assert math.isclose(score, 0.50)
    assert (won, lost, void, pending) == (1, 1, 0, 0)


def test_fixture_balanced_hp_score_returns_none_when_only_void_or_pending() -> None:
    score, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("VOID", "PUSH"),
            ("PENDING", "PENDING_RESULT"),
        ]
    )
    assert score is None
    assert (won, lost, void, pending) == (0, 0, 1, 1)


def test_separate_priors_and_shrinkage_formula() -> None:
    inputs = [
        CompositeLeagueInput(
            team_result_fixtures=100,
            team_result_success_sum=45.0,
            hp_fixtures=100,
            hp_score_sum=90.0,
        ),
        CompositeLeagueInput(
            team_result_fixtures=100,
            team_result_success_sum=55.0,
            hp_fixtures=100,
            hp_score_sum=80.0,
        ),
    ]
    priors = compute_global_priors(inputs)
    assert priors.team_result_total_fixtures == 200
    assert priors.team_result_prior is not None
    assert math.isclose(priors.team_result_prior, 0.50)
    assert priors.hp_total_fixtures == 200
    assert priors.hp_prior is not None
    assert math.isclose(priors.hp_prior, 0.85)

    t_adj = compute_adjusted_rate(45.0, 100, priors.team_result_prior, 20.0)
    h_adj = compute_adjusted_rate(90.0, 100, priors.hp_prior, 20.0)
    assert t_adj == pytest.approx((45.0 + 20.0 * 0.50) / 120.0)
    assert h_adj == pytest.approx((90.0 + 20.0 * 0.85) / 120.0)

    res = compute_composite_performance(inputs[0], priors)
    assert res.status == "QUALIFIED"
    assert res.sample_confidence == "HIGH"
    assert res.composite_score == pytest.approx(0.30 * t_adj + 0.70 * h_adj)


def test_small_sample_two_wins_cannot_be_qualified_or_100_percent() -> None:
    priors = CompositePriors(
        team_result_prior=0.4766,
        team_result_total_fixtures=9492,
        hp_prior=0.8746,
        hp_total_fixtures=9473,
    )
    small = CompositeLeagueInput(
        team_result_fixtures=2,
        team_result_success_sum=2.0,
        hp_fixtures=2,
        hp_score_sum=2.0,
        hp_won_selections=2,
    )
    res = compute_composite_performance(small, priors)
    assert res.status == "PROVISIONAL"
    assert res.sample_confidence == "PROVISIONAL"
    assert res.composite_score is None
    assert res.team_result_raw_rate == pytest.approx(1.0)
    assert res.hp_raw_rate == pytest.approx(1.0)
    assert res.team_result_adjusted_rate is not None
    assert res.team_result_adjusted_rate < 0.55
    assert res.hp_adjusted_rate is not None
    assert res.hp_adjusted_rate < 0.90


def test_missing_component_never_zeroed_or_silently_reweighted() -> None:
    priors = CompositePriors(
        team_result_prior=0.48,
        team_result_total_fixtures=1000,
        hp_prior=0.87,
        hp_total_fixtures=1000,
    )
    only_1x2 = CompositeLeagueInput(
        team_result_fixtures=60,
        team_result_success_sum=36.0,
        hp_fixtures=0,
        hp_score_sum=0.0,
    )
    res = compute_composite_performance(only_1x2, priors)
    assert res.status == "PROVISIONAL"
    assert res.composite_score is None
    assert res.team_result_adjusted_rate is not None
    assert res.hp_raw_rate is None
    assert res.hp_adjusted_rate is None

    empty = CompositeLeagueInput(
        team_result_fixtures=0,
        team_result_success_sum=0.0,
        hp_fixtures=0,
        hp_score_sum=0.0,
    )
    res_empty = compute_composite_performance(empty, priors)
    assert res_empty.status == "INSUFFICIENT"
    assert res_empty.sample_confidence == "INSUFFICIENT"
    assert res_empty.composite_score is None
    assert res_empty.team_result_adjusted_rate is None
    assert res_empty.hp_adjusted_rate is None


def test_single_fixture_many_selections_counts_as_one_observation() -> None:
    """Four settled selections inside one fixture count as N=1, not N=4."""
    score_f1, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("WON", "WIN"),
            ("WON", "WIN"),
            ("WON", "WIN"),
            ("LOST", "LOSS"),
            ("VOID", "PUSH"),
            ("VOID", "MATCH_VOID"),
            ("PENDING", "PENDING_RESULT"),
        ]
    )
    assert score_f1 == pytest.approx(0.75)
    assert (won, lost, void, pending) == (3, 1, 2, 1)

    score_f2, *_ = compute_fixture_hp_score([("WON", "HALF_WON"), ("LOST", "HALF_LOST")])
    assert score_f2 == pytest.approx(0.50)

    # League has 2 fixtures (f1 with 4 settled selections, f2 with 2). Equal weight per fixture!
    priors = CompositePriors(0.48, 1000, 0.87, 1000)
    inp = CompositeLeagueInput(
        team_result_fixtures=2,
        team_result_success_sum=1.0,
        hp_fixtures=2,
        hp_score_sum=score_f1 + score_f2,
        hp_won_selections=4,
        hp_lost_selections=2,
        hp_void_selections=2,
        hp_pending_selections=1,
    )
    res = compute_composite_performance(inp, priors)
    assert res.hp_fixtures == 2
    assert res.hp_raw_rate == pytest.approx((0.75 + 0.50) / 2.0)


def test_db_refresh_fixture_summary_edge_cases_and_resumable_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Controlled DB test covering all settlement states, dedup, retries & mid-backfill resume."""
    db_url = os.environ.get("TEST_DATABASE_URL", "")
    if not db_url:
        pytest.skip("requires disposable superuser TEST_DATABASE_URL (make integration)")

    comp_id = uuid4()
    season_id = uuid4()
    home_id = uuid4()
    away_id = uuid4()
    fixture_id = uuid4()
    fixture_id_2 = uuid4()
    forecast_old = uuid4()
    forecast_new = uuid4()
    snapshot_id = uuid4()
    now = datetime.now(UTC)

    with psycopg.connect(db_url) as conn:
        try:
            with conn.cursor() as cur:
                cur_db = cur.execute("SELECT current_database()").fetchone()[0]
                assert "test" in cur_db or cur_db.startswith("mf_dev_"), (
                    f"Refusing write to non-test DB: {cur_db}"
                )

                cur.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
                cur.execute(
                    "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
                    (season_id, comp_id),
                )
                cur.execute(
                    """
                    INSERT INTO football.product_competitions (
                        competition_id, name, country, continent, competition_type, season_label,
                        availability_status, source_roles, updated_at
                    ) VALUES (%s, %s, %s, %s, 'LEAGUE', '2026/27', 'NO_FIXTURES', '{}'::jsonb, %s)
                    """,
                    (comp_id, "LPS Test League", "Testland", "Europe", now),
                )
                cur.execute(
                    "INSERT INTO football.teams (id) VALUES (%s), (%s)",
                    (home_id, away_id),
                )
                cur.execute(
                    """
                    INSERT INTO football.product_teams (team_id, name, country, updated_at)
                    VALUES (%s, 'Home FC', 'Testland', %s), (%s, 'Away FC', 'Testland', %s)
                    """,
                    (home_id, now, away_id, now),
                )
                cur.execute(
                    """
                    INSERT INTO football.matches (id, competition_id, season_id)
                    VALUES (%s, %s, %s), (%s, %s, %s)
                    """,
                    (fixture_id, comp_id, season_id, fixture_id_2, comp_id, season_id),
                )
                from tests.integration.provider_control import admit_provider

                prov_code = "football_data_uk"
                prov_row = cur.execute(
                    "SELECT id FROM football.providers WHERE code = %s",
                    (prov_code,),
                ).fetchone()
                if prov_row is None:
                    new_prov_id = uuid4()
                    cur.execute(
                        "INSERT INTO football.providers (id, code, name, source_type) VALUES (%s, %s, %s, 'http_api')",
                        (new_prov_id, prov_code, "Football-Data UK (LPS test)"),
                    )
                    prov_row = (new_prov_id,)
                admit_provider(conn, prov_code)
                cur.execute(
                    """
                    INSERT INTO football.source_snapshots (
                        id, provider_id, source_identity, source_revision,
                        acquired_at, manifest_path, manifest_sha256, status
                    ) VALUES (%s, %s, %s, 'rev-1', %s, %s, repeat('b', 64), 'validated')
                    """,
                    (snapshot_id, prov_row[0], f"lps-test-{snapshot_id}", now, f"raw/lps-test-{snapshot_id}.json"),
                )
                with fixture_attribution(conn, snapshot_id):
                    cur.execute(
                        """
                        INSERT INTO football.product_fixtures (
                            fixture_id, competition_id, home_team_id, away_team_id,
                            kickoff_at, status, result_score_basis, identity_status,
                            home_score, away_score, forecast_availability, updated_at
                        ) VALUES
                            (%s, %s, %s, %s, %s, 'FINISHED', 'REGULATION_90', 'VERIFIED', 2, 1, 'FORECAST_AVAILABLE', %s),
                            (%s, %s, %s, %s, %s, 'CANCELLED', 'UNKNOWN', 'VERIFIED', NULL, NULL, 'FORECAST_AVAILABLE', %s)
                        """,
                        (
                            fixture_id, comp_id, home_id, away_id, now - timedelta(days=2), now,
                            fixture_id_2, comp_id, away_id, home_id, now - timedelta(days=1), now,
                        ),
                    )

                rows_to_insert = [
                    # Duplicate (market_id, selection_key) across two forecasts: older LOST should be overridden by newer WON
                    (fixture_id, forecast_old, "M", "v1", "TEAM_GOALS", "HOME_OVER_0_5", "LOST", "LOSS", now - timedelta(hours=3)),
                    (fixture_id, forecast_new, "M", "v1", "TEAM_GOALS", "HOME_OVER_0_5", "WON", "WIN", now - timedelta(hours=1)),
                    # Standard LOSS
                    (fixture_id, forecast_new, "M", "v1", "RESULT_1X2", "AWAY", "LOST", "LOSS", now - timedelta(hours=1)),
                    # Partial outcomes
                    (fixture_id, forecast_new, "M", "v1", "ASIAN_GOAL_HANDICAP", "HOME_-0.25", "WON", "HALF_WON", now - timedelta(hours=1)),
                    (fixture_id, forecast_new, "M", "v1", "ASIAN_GOAL_HANDICAP", "AWAY_+0.25", "LOST", "HALF_LOST", now - timedelta(hours=1)),
                    # Void / Push / Pending (must be excluded from denominator)
                    (fixture_id, forecast_new, "M", "v1", "DRAW_NO_BET", "HOME", "VOID", "PUSH", now - timedelta(hours=1)),
                    (fixture_id, forecast_new, "M", "v1", "BTTS", "YES", "VOID", "MATCH_VOID", now - timedelta(hours=1)),
                    (fixture_id, forecast_new, "M", "v1", "CLEAN_SHEET", "HOME_NO", "PENDING", "PENDING_RESULT", now - timedelta(hours=1)),
                    # Second fixture with only MATCH_VOID -> fixture_score must be NULL
                    (fixture_id_2, forecast_new, "M", "v1", "RESULT_1X2", "HOME", "VOID", "MATCH_VOID", now - timedelta(hours=1)),
                ]
                for fid, fcid, mid, mver, market_id, sk, outcome, detail, ts in rows_to_insert:
                    cur.execute(
                        """
                        INSERT INTO football.high_probability_prediction_settlements (
                            fixture_id, forecast_id, model_id, model_version, market_id, selection_key,
                            outcome, outcome_detail, fixture_status, score_basis, policy_version, settled_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'FINISHED', 'REGULATION_90', 1, %s, %s)
                        """,
                        (fid, fcid, mid, mver, market_id, sk, outcome, detail, ts, ts),
                    )

                _refresh_fixture_summary(cur, fixture_id)
                _refresh_fixture_summary(cur, fixture_id_2)

                s1 = cur.execute(
                    """
                    SELECT settled_selections, won_selections, lost_selections, void_selections,
                           pending_selections, score_sum, fixture_score, market_breakdown
                    FROM football.high_probability_fixture_summaries
                    WHERE fixture_id = %s
                    """,
                    (fixture_id,),
                ).fetchone()
                assert s1 is not None
                assert s1[:5] == (4, 2, 2, 2, 1)
                assert s1[5] == pytest.approx(2.0)  # 1.0 + 0.0 + 0.75 + 0.25
                assert s1[6] == pytest.approx(0.50)
                assert s1[7]["TEAM_GOALS"]["won"] == 1
                assert s1[7]["TEAM_GOALS"]["lost"] == 0

                s2 = cur.execute(
                    """
                    SELECT settled_selections, void_selections, fixture_score
                    FROM football.high_probability_fixture_summaries
                    WHERE fixture_id = %s
                    """,
                    (fixture_id_2,),
                ).fetchone()
                assert s2 == (0, 1, None)

                # Simulate settlement update / retry: PENDING -> WON
                cur.execute(
                    """
                    UPDATE football.high_probability_prediction_settlements
                    SET outcome = 'WON', outcome_detail = 'WIN', updated_at = %s
                    WHERE fixture_id = %s AND market_id = 'CLEAN_SHEET' AND selection_key = 'HOME_NO'
                    """,
                    (now, fixture_id),
                )
                _refresh_fixture_summary(cur, fixture_id)
                s1_retry = cur.execute(
                    """
                    SELECT settled_selections, won_selections, lost_selections, pending_selections, score_sum, fixture_score
                    FROM football.high_probability_fixture_summaries
                    WHERE fixture_id = %s
                    """,
                    (fixture_id,),
                ).fetchone()
                assert s1_retry == (5, 3, 2, 0, pytest.approx(3.0), pytest.approx(0.60))

                # Delete summary rows and commit synthetic data so backfill transactions see it.
                cur.execute(
                    "DELETE FROM football.high_probability_fixture_summaries WHERE fixture_id = ANY(%s)",
                    ([fixture_id, fixture_id_2],),
                )
            conn.commit()

            # Simulate an interruption on the 2nd fixture during chunked backfill (batch_size=1).
            from football.product import high_probability_settlement as hps

            real_refresh = hps._refresh_fixture_summary
            call_count = 0

            def _interrupt_on_second(cursor: object, fid: object) -> None:
                nonlocal call_count
                call_count += 1
                if call_count == 2:
                    raise RuntimeError("simulated mid-backfill interruption")
                real_refresh(cursor, fid)  # type: ignore[arg-type]

            monkeypatch.setattr(hps, "_refresh_fixture_summary", _interrupt_on_second)
            with pytest.raises(RuntimeError, match="simulated mid-backfill interruption"):
                backfill_high_probability_fixture_summaries(conn, batch_size=1)

            # Partial progress from batch 1 survived without corruption.
            partial_count = conn.execute(
                "SELECT COUNT(*) FROM football.high_probability_fixture_summaries WHERE fixture_id = ANY(%s)",
                ([fixture_id, fixture_id_2],),
            ).fetchone()
            assert partial_count == (1,)

            # Retry / resume cleanly without the injected failure -> idempotent completion.
            monkeypatch.setattr(hps, "_refresh_fixture_summary", real_refresh)
            stats1 = backfill_high_probability_fixture_summaries(conn, batch_size=1)
            stats2 = backfill_high_probability_fixture_summaries(conn, batch_size=1)
            assert stats1["fixtures_refreshed"] >= 2
            assert stats2["fixtures_refreshed"] == stats1["fixtures_refreshed"]
            after = conn.execute(
                "SELECT settled_selections, fixture_score FROM football.high_probability_fixture_summaries WHERE fixture_id = %s",
                (fixture_id,),
            ).fetchone()
            assert after == (5, pytest.approx(0.60))
            after_2 = conn.execute(
                "SELECT settled_selections, void_selections, fixture_score FROM football.high_probability_fixture_summaries WHERE fixture_id = %s",
                (fixture_id_2,),
            ).fetchone()
            assert after_2 == (0, 1, None)
        finally:
            conn.rollback()
            with conn.transaction(), conn.cursor() as cleanup:
                cleanup.execute("SET LOCAL session_replication_role = replica")
                cleanup.execute(
                    "DELETE FROM football.high_probability_fixture_summaries WHERE fixture_id = ANY(%s)",
                    ([fixture_id, fixture_id_2],),
                )
                cleanup.execute(
                    "DELETE FROM football.high_probability_prediction_settlements WHERE fixture_id = ANY(%s)",
                    ([fixture_id, fixture_id_2],),
                )
                cleanup.execute(
                    "DELETE FROM football.product_fixtures WHERE fixture_id = ANY(%s)",
                    ([fixture_id, fixture_id_2],),
                )
                cleanup.execute(
                    "DELETE FROM football.source_snapshots WHERE id = %s",
                    (snapshot_id,),
                )
                cleanup.execute(
                    "DELETE FROM football.providers WHERE code = 'football_data_uk' AND name = 'Football-Data UK (LPS test)'"
                )
                cleanup.execute(
                    "DELETE FROM football.matches WHERE id = ANY(%s)",
                    ([fixture_id, fixture_id_2],),
                )
                cleanup.execute(
                    "DELETE FROM football.product_teams WHERE team_id = ANY(%s)",
                    ([home_id, away_id],),
                )
                cleanup.execute(
                    "DELETE FROM football.teams WHERE id = ANY(%s)",
                    ([home_id, away_id],),
                )
                cleanup.execute(
                    "DELETE FROM football.product_competitions WHERE competition_id = %s",
                    (comp_id,),
                )
                cleanup.execute(
                    "DELETE FROM football.seasons WHERE id = %s",
                    (season_id,),
                )
                cleanup.execute(
                    "DELETE FROM football.competitions WHERE id = %s",
                    (comp_id,),
                )


def test_backfill_resumable_batch_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify backfill pages by fixture_id and is safe to interrupt/resume idempotently."""
    from contextlib import nullcontext
    from football.product import high_probability_settlement as hps

    all_ids = sorted([uuid4() for _ in range(5)])
    refreshed: list[object] = []

    class _FakeCursor:
        def __enter__(self) -> _FakeCursor:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def execute(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
            if "WHERE fixture_id > %s" in sql:
                cursor_id, limit = params
                self._rows = [(fid,) for fid in all_ids if fid > cursor_id][: int(limit)]  # type: ignore[arg-type]
            else:
                (limit,) = params
                self._rows = [(fid,) for fid in all_ids][: int(limit)]  # type: ignore[arg-type]
            return self

        def fetchall(self) -> list[tuple[object]]:
            return self._rows

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

        def transaction(self) -> object:
            return nullcontext()

    def _fake_refresh(_cursor: object, fixture_id: object) -> None:
        refreshed.append(fixture_id)

    monkeypatch.setattr(hps, "_refresh_fixture_summary", _fake_refresh)

    stats = backfill_high_probability_fixture_summaries(_FakeConn(), batch_size=2)  # type: ignore[arg-type]
    assert stats == {"fixtures_scanned": 5, "fixtures_refreshed": 5}
    assert refreshed == all_ids

    # Re-running the backfill processes every fixture idempotently without skipping or duplicating.
    refreshed.clear()
    stats_rerun = backfill_high_probability_fixture_summaries(_FakeConn(), batch_size=2)  # type: ignore[arg-type]
    assert stats_rerun == {"fixtures_scanned": 5, "fixtures_refreshed": 5}
    assert refreshed == all_ids

