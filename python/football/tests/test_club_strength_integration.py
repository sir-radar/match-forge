from __future__ import annotations

import io
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from football.forecasting.club_strength_evaluation import (
    ALL_COHORTS,
    ClubStrengthObservationRecord,
    EvaluationFixtureRecord,
    evaluate_fixtures,
    is_continental_club_competition,
    is_cross_league_encounter,
    select_pre_match_observation,
)
from football.forecasting.club_strength_model import (
    ClubStrengthGoalModelV1,
    ClubStrengthSnapshotInput,
    ClubStrengthTrainingRowV1,
    ClubStrengthTransferableParametersV1,
    club_strength_expected_goals,
    fit_club_strength_parameters,
)
from football.forecasting.pitchapi_v3 import (
    MatchHistoryFeaturesV1,
    TeamHistoryFeaturesV1,
    TransferableGoalModelV1,
    TransferableParametersV1,
)
from football.identity.countries import country_keys
from football.product.club_strength_sync import _CanonicalTeamIndex, resolve_canonical_club_id
from football.product.forecast_interpretation import club_strength_context_claims
from football.providers.statsultra import StatsUltraClubRating, fetch_statsultra_html


def _base_params() -> TransferableParametersV1:
    return TransferableParametersV1(
        home_intercept=0.57,
        away_intercept=0.37,
        attack_goals_weight=0.49,
        defense_goals_weight=0.14,
        beta_xg_for=0.0,
        population_goal_mean=1.5,
        population_npxg_mean=1.4,
    )


def _features(h_gf: float, h_ga: float, a_gf: float, a_ga: float) -> MatchHistoryFeaturesV1:
    return MatchHistoryFeaturesV1(
        home=TeamHistoryFeaturesV1(10, h_gf, h_ga, 0.0),
        away=TeamHistoryFeaturesV1(10, a_gf, a_ga, 0.0),
    )


def test_fetch_statsultra_html_retries_5xx_and_fails_fast_on_404() -> None:
    calls = 0

    class _Resp(io.BytesIO):
        status = 200

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def flaky_urlopen(req: object, timeout: float = 20.0) -> _Resp:
        nonlocal calls
        calls += 1
        if calls < 2:
            raise HTTPError("https://statsultra.com/club-strength/", 503, "busy", {}, None)  # type: ignore[arg-type]
        return _Resp(b"<html>ok</html>")

    with patch("football.providers.statsultra.urlopen", side_effect=flaky_urlopen):
        html = fetch_statsultra_html(max_attempts=3, backoff_seconds=0.0)
    assert html == "<html>ok</html>"
    assert calls == 2

    def not_found(req: object, timeout: float = 20.0) -> _Resp:
        raise HTTPError("https://statsultra.com/club-strength/", 404, "missing", {}, None)  # type: ignore[arg-type]

    with (
        patch("football.providers.statsultra.urlopen", side_effect=not_found),
        pytest.raises(HTTPError),
    ):
        fetch_statsultra_html(max_attempts=3, backoff_seconds=0.0)


def test_resolve_canonical_club_id_requires_country_and_unambiguity() -> None:
    assert country_keys("Türkiye") == frozenset({"turkey"})
    uid1, uid2, uid3 = uuid4(), uuid4(), uuid4()
    index = _CanonicalTeamIndex(
        by_native_id={"barcelona": uid1},
        by_name_and_country={
            ("arsenal", "england"): (uid2,),
            ("rangers", "scotland"): (uid2, uid3),  # ambiguous
        },
    )
    club_native = StatsUltraClubRating(
        "barcelona",
        "Barcelona",
        "BAR",
        "La Liga",
        "Spain",
        "esp",
        90.8,
        91.8,
        89.6,
        1,
        1,
        1,
        1,
        20,
        0,
        0.3,
        1.3,
        (895, 908),
        None,
    )
    assert resolve_canonical_club_id(club_native, index) == uid1

    club_wrong_country = StatsUltraClubRating(
        "arsenal-tula",
        "Arsenal",
        "ARS",
        "Premier League",
        "Russia",
        "rus",
        40.0,
        40.0,
        40.0,
        300,
        300,
        300,
        10,
        16,
        0,
        0.0,
        0.0,
        (400, 400),
        None,
    )
    assert resolve_canonical_club_id(club_wrong_country, index) is None

    club_ambiguous = StatsUltraClubRating(
        "rangers",
        "Rangers",
        "RAN",
        "Premiership",
        "Scotland",
        "sco",
        60.0,
        60.0,
        60.0,
        120,
        120,
        120,
        2,
        12,
        0,
        0.0,
        0.0,
        (600, 600),
        None,
    )
    assert resolve_canonical_club_id(club_ambiguous, index) is None


def test_club_strength_model_fallback_symmetry_and_fitting() -> None:
    base = _base_params()
    feats = _features(1.5, 1.2, 1.5, 1.2)
    params = ClubStrengthTransferableParametersV1(
        base=base,
        strength_overall_weight=0.8,
        strength_attack_weight=0.2,
        strength_defence_weight=0.2,
        cross_league_strength_weight=0.3,
        cross_league_home_offset=-0.05,
    )
    # Missing strength -> identical to baseline TransferableGoalModelV1
    base_fc = TransferableGoalModelV1(base).forecast_features(feats)
    fallback_fc = ClubStrengthGoalModelV1(params).forecast_features(feats, None)
    assert fallback_fc.lambda_home == pytest.approx(base_fc.lambda_home)
    assert fallback_fc.lambda_away == pytest.approx(base_fc.lambda_away)

    # Stronger away club increases away expected goals and lowers home expected goals
    stronger_away = ClubStrengthSnapshotInput(
        provider_code="statsultra",
        observed_date=date(2026, 12, 16),
        source_updated_at=datetime(2026, 12, 16, 1, 35, tzinfo=UTC),
        home_overall=60.0,
        away_overall=85.0,
        home_attack=60.0,
        away_attack=85.0,
        home_defence=60.0,
        away_defence=85.0,
        cross_league=True,
    )
    lh, la = club_strength_expected_goals(params, feats, stronger_away)
    assert la > lh

    rows = [
        ClubStrengthTrainingRowV1(feats, stronger_away, 1, 2),
        ClubStrengthTrainingRowV1(
            feats,
            ClubStrengthSnapshotInput(
                "statsultra",
                date(2026, 12, 16),
                None,
                85.0,
                60.0,
                85.0,
                60.0,
                85.0,
                60.0,
                cross_league=False,
            ),
            3,
            0,
        ),
    ]
    fitted = fit_club_strength_parameters(rows, base)
    assert fitted.strength_overall_weight > 0.0


def test_temporal_leakage_guard_and_dynamic_classification() -> None:
    kickoff = datetime(2026, 12, 17, 20, 0, tzinfo=UTC)
    team = uuid4()
    same_day_obs = ClubStrengthObservationRecord(
        "statsultra",
        team,
        date(2026, 12, 17),
        datetime(2026, 12, 17, 1, 34, tzinfo=UTC),
        datetime(2026, 12, 17, 2, 30, tzinfo=UTC),
        80.0,
        80.0,
        80.0,
        10,
    )
    future_pub_obs = ClubStrengthObservationRecord(
        "statsultra",
        team,
        date(2026, 12, 16),
        datetime(2026, 12, 17, 21, 0, tzinfo=UTC),
        datetime(2026, 12, 17, 21, 5, tzinfo=UTC),
        80.0,
        80.0,
        80.0,
        10,
    )
    valid_obs = ClubStrengthObservationRecord(
        "statsultra",
        team,
        date(2026, 12, 16),
        datetime(2026, 12, 16, 1, 34, tzinfo=UTC),
        datetime(2026, 12, 16, 2, 30, tzinfo=UTC),
        78.5,
        79.0,
        78.0,
        12,
    )
    selected = select_pre_match_observation([same_day_obs, future_pub_obs, valid_obs], kickoff)
    assert selected == valid_obs
    assert select_pre_match_observation([same_day_obs, future_pub_obs], kickoff) is None

    assert is_continental_club_competition("CUP", "Europe", "UEFA Champions League")
    assert is_continental_club_competition("CUP", "Africa", "CAF Champions League")
    assert is_continental_club_competition("CUP", "Asia", "AFC Champions League Elite")
    assert not is_continental_club_competition("CUP", "International", "Friendlies Clubs")
    assert is_cross_league_encounter("Spain", "England", "CUP", "Europe", "UEFA Champions League")


def test_evaluate_fixtures_cohorts_and_interpretation() -> None:
    base = _base_params()
    t1, t2 = uuid4(), uuid4()
    start = datetime(2026, 10, 1, 18, 0, tzinfo=UTC)
    obs = {
        t1: [
            ClubStrengthObservationRecord(
                "statsultra",
                t1,
                date(2026, 9, 30),
                datetime(2026, 9, 30, 1, 34, tzinfo=UTC),
                datetime(2026, 9, 30, 2, 30, tzinfo=UTC),
                62.0,
                62.0,
                62.0,
                90,
            )
        ],
        t2: [
            ClubStrengthObservationRecord(
                "statsultra",
                t2,
                date(2026, 9, 30),
                datetime(2026, 9, 30, 1, 34, tzinfo=UTC),
                datetime(2026, 9, 30, 2, 30, tzinfo=UTC),
                85.0,
                86.0,
                84.0,
                5,
            )
        ],
    }
    fixtures = []
    for i in range(6):
        fixtures.append(
            EvaluationFixtureRecord(
                fixture_id=uuid4(),
                kickoff_at=start + timedelta(days=i),
                competition_id=uuid4(),
                competition_name="UEFA Champions League",
                competition_type="CUP",
                geographic_scope="Europe",
                home_team_id=t1,
                away_team_id=t2,
                home_country="Norway",
                away_country="Spain",
                home_score=0,
                away_score=2,
                features=_features(2.0, 0.8, 1.1, 1.2),  # home better form, away much stronger
            )
        )
    report = evaluate_fixtures(fixtures, obs, base, min_eval_matches=100)
    assert report["status"] == "INSUFFICIENT_HISTORY"
    assert report["promotion_eligible"] is False
    assert report["matched_fixtures"] == 6
    cohorts = report["cohorts"]
    assert isinstance(cohorts, dict)
    assert set(cohorts) == set(ALL_COHORTS)
    assert cohorts["continental"]["statsultra"]["n"] == 3
    assert cohorts["cross_league_continental"]["statsultra"]["n"] == 3
    assert cohorts["stronger_away_better_home_form"]["statsultra"]["n"] == 3
    assert cohorts["substantial_strength_diff"]["statsultra"]["n"] == 3

    claims = club_strength_context_claims(
        home_rating=62.0,
        away_rating=85.0,
        home_form_gd=1.2,
        away_form_gd=-0.1,
        home_advantage_intercept_diff=0.2085,
        model_algorithm_version="transferable-rolling-goals-poisson-v1-rolling10-v2",
    )
    assert claims is not None
    assert claims["signal_alignment"] == "CONFLICT"
    assert claims["material_influence"] is False
    assert "did not alter" in claims["summary"]
