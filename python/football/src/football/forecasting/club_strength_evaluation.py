"""Leak-free current-season backtesting and prospective shadow evaluation for club strength."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import psycopg

from football.forecasting.club_strength_model import (
    ClubStrengthGoalModelV1,
    ClubStrengthSnapshotInput,
    ClubStrengthTrainingRowV1,
    fit_club_strength_parameters,
)
from football.forecasting.pitchapi_v3 import (
    MatchHistoryFeaturesV1,
    TransferableGoalModelV1,
    TransferableParametersV1,
    team_history_features,
)
from football.product.domain import MINIMUM_HISTORY_MATCHES, FinishedMatch, _team_history

CONTINENTAL_SCOPES = frozenset(
    {
        "Europe",
        "Africa",
        "Asia",
        "North & Central America",
        "Oceania",
        "South America",
        "International",
        "World",
    }
)
SUBSTANTIAL_STRENGTH_DIFF = 10.0
MIN_EVALUATION_MATCHES = 100
_EPS = 1e-9


@dataclass(frozen=True, slots=True)
class ClubStrengthObservationRecord:
    provider_code: str
    canonical_team_id: UUID
    observed_date: date
    source_updated_at: datetime | None
    ingested_at: datetime
    overall_rating: float
    attack_rating: float | None
    defence_rating: float | None
    global_rank: int
    gender: str = "MEN"


@dataclass(frozen=True, slots=True)
class EvaluationFixtureRecord:
    fixture_id: UUID
    kickoff_at: datetime
    competition_id: UUID
    competition_name: str
    competition_type: str
    geographic_scope: str | None
    home_team_id: UUID
    away_team_id: UUID
    home_country: str | None
    away_country: str | None
    home_score: int
    away_score: int
    features: MatchHistoryFeaturesV1


def is_continental_club_competition(
    competition_type: str, geographic_scope: str | None, competition_name: str
) -> bool:
    """Classify continental/intercontinental club competitions dynamically without hardcoding."""
    scope = (geographic_scope or "").strip()
    name = competition_name.casefold()
    if "friendly" in name or "friendlies" in name:
        return False
    if scope in CONTINENTAL_SCOPES and competition_type.upper() == "CUP":
        return True
    return scope in CONTINENTAL_SCOPES and any(
        token in name
        for token in ("champions", "europa", "conference", "confederation", "libertadores", "cup")
    )


def is_domestic_league_competition(competition_type: str, geographic_scope: str | None) -> bool:
    scope = (geographic_scope or "").strip()
    return competition_type.upper() == "LEAGUE" and scope not in CONTINENTAL_SCOPES


def is_cross_league_encounter(
    home_country: str | None,
    away_country: str | None,
    competition_type: str,
    geographic_scope: str | None,
    competition_name: str,
) -> bool:
    h = (home_country or "").strip().casefold()
    a = (away_country or "").strip().casefold()
    if h and a and h != a:
        return True
    return is_continental_club_competition(competition_type, geographic_scope, competition_name)


def select_pre_match_observation(
    observations: Sequence[ClubStrengthObservationRecord],
    kickoff_at: datetime,
    *,
    gender: str | None = None,
    provider_code: str | None = None,
) -> ClubStrengthObservationRecord | None:
    """Return latest observation strictly published, ingested, and dated before kickoff_at."""
    kickoff_utc = kickoff_at.astimezone(UTC) if kickoff_at.tzinfo is not None else kickoff_at
    kickoff_date = kickoff_utc.date()
    eligible = [
        obs
        for obs in observations
        if (gender is None or obs.gender == gender)
        and (provider_code is None or obs.provider_code == provider_code)
        and obs.observed_date < kickoff_date
        and obs.ingested_at < kickoff_at
        and (obs.source_updated_at is None or obs.source_updated_at < kickoff_at)
    ]
    if not eligible:
        return None
    return max(
        eligible,
        key=lambda obs: (obs.observed_date, obs.source_updated_at or obs.ingested_at),
    )


def _form_advantage(features: MatchHistoryFeaturesV1) -> float:
    """Positive when home team has stronger recent goal-difference form than away."""
    home_gd = features.home.goals_for_mean - features.home.goals_against_mean
    away_gd = features.away.goals_for_mean - features.away.goals_against_mean
    return home_gd - away_gd


def _score_forecast(
    p_home: float,
    p_draw: float,
    p_away: float,
    p_over25: float,
    p_btts: float,
    home_goals: int,
    away_goals: int,
) -> dict[str, float]:
    y_h = 1.0 if home_goals > away_goals else 0.0
    y_d = 1.0 if home_goals == away_goals else 0.0
    y_a = 1.0 if home_goals < away_goals else 0.0
    p_true = max(p_home if y_h else (p_draw if y_d else p_away), _EPS)
    log_loss = -math.log(p_true)
    brier = (p_home - y_h) ** 2 + (p_draw - y_d) ** 2 + (p_away - y_a) ** 2
    pred_outcome = max(
        ((p_home, 0), (p_draw, 1), (p_away, 2)),
        key=lambda item: item[0],
    )[1]
    actual_outcome = 0 if y_h else (1 if y_d else 2)
    correct = 1.0 if pred_outcome == actual_outcome else 0.0

    y_over25 = 1.0 if (home_goals + away_goals) >= 3 else 0.0
    p_o25 = min(max(p_over25, _EPS), 1.0 - _EPS)
    over25_ll = -(y_over25 * math.log(p_o25) + (1.0 - y_over25) * math.log(1.0 - p_o25))

    y_btts = 1.0 if (home_goals > 0 and away_goals > 0) else 0.0
    p_bt = min(max(p_btts, _EPS), 1.0 - _EPS)
    btts_ll = -(y_btts * math.log(p_bt) + (1.0 - y_btts) * math.log(1.0 - p_bt))

    return {
        "log_loss": log_loss,
        "brier": brier,
        "correct": correct,
        "p_home": p_home,
        "p_draw": p_draw,
        "p_away": p_away,
        "y_home": y_h,
        "y_draw": y_d,
        "y_away": y_a,
        "over25_ll": over25_ll,
        "btts_ll": btts_ll,
    }


def _aggregate_metrics(rows: Sequence[dict[str, float]]) -> dict[str, float | int | None]:
    n = len(rows)
    if n == 0:
        return {"n": 0}
    return {
        "n": n,
        "log_loss": round(sum(r["log_loss"] for r in rows) / n, 6),
        "brier": round(sum(r["brier"] for r in rows) / n, 6),
        "accuracy": round(sum(r["correct"] for r in rows) / n, 6),
        "pred_home": round(sum(r["p_home"] for r in rows) / n, 4),
        "act_home": round(sum(r["y_home"] for r in rows) / n, 4),
        "pred_draw": round(sum(r["p_draw"] for r in rows) / n, 4),
        "act_draw": round(sum(r["y_draw"] for r in rows) / n, 4),
        "pred_away": round(sum(r["p_away"] for r in rows) / n, 4),
        "act_away": round(sum(r["y_away"] for r in rows) / n, 4),
        "over_2_5_log_loss": round(sum(r["over25_ll"] for r in rows) / n, 6),
        "btts_log_loss": round(sum(r["btts_ll"] for r in rows) / n, 6),
    }


def _cohorts_for_fixture(
    fixture: EvaluationFixtureRecord,
    strength: ClubStrengthSnapshotInput,
) -> tuple[str, ...]:
    cohorts: list[str] = []
    continental = is_continental_club_competition(
        fixture.competition_type, fixture.geographic_scope, fixture.competition_name
    )
    domestic = is_domestic_league_competition(fixture.competition_type, fixture.geographic_scope)
    if continental:
        cohorts.append("continental")
    if domestic:
        cohorts.append("domestic_league")
    if continental and strength.cross_league:
        cohorts.append("cross_league_continental")

    strength_diff = strength.home_overall - strength.away_overall
    form_diff = _form_advantage(fixture.features)

    if strength_diff < 0.0 and form_diff > 0.0:
        cohorts.append("stronger_away_better_home_form")
    if strength_diff > 0.0 and form_diff < 0.0:
        cohorts.append("stronger_home_better_away_form")

    if (strength_diff > 0.0 and form_diff > 0.0) or (strength_diff < 0.0 and form_diff < 0.0):
        cohorts.append("strength_form_agree")
    elif (strength_diff > 0.0 and form_diff < 0.0) or (strength_diff < 0.0 and form_diff > 0.0):
        cohorts.append("strength_form_conflict")

    if abs(strength_diff) >= SUBSTANTIAL_STRENGTH_DIFF:
        cohorts.append("substantial_strength_diff")
    else:
        cohorts.append("marginal_strength_diff")

    return tuple(cohorts)


ALL_COHORTS = (
    "continental",
    "domestic_league",
    "cross_league_continental",
    "stronger_away_better_home_form",
    "stronger_home_better_away_form",
    "strength_form_agree",
    "strength_form_conflict",
    "substantial_strength_diff",
    "marginal_strength_diff",
)


def evaluate_fixtures(
    fixtures: Sequence[EvaluationFixtureRecord],
    observations_by_team: Mapping[UUID, Sequence[ClubStrengthObservationRecord]],
    base_parameters: TransferableParametersV1,
    *,
    train_fraction: float = 0.5,
    min_eval_matches: int = MIN_EVALUATION_MATCHES,
) -> dict[str, object]:
    """Run leak-free chronological evaluation of baseline vs StatsUltra shadow model."""
    ordered = sorted(fixtures, key=lambda f: (f.kickoff_at, str(f.fixture_id)))
    all_obs = [obs for items in observations_by_team.values() for obs in items]
    earliest_snapshot_date = min((o.observed_date for o in all_obs), default=None)

    matched: list[tuple[EvaluationFixtureRecord, ClubStrengthSnapshotInput]] = []
    for fixture in ordered:
        home_obs = select_pre_match_observation(
            observations_by_team.get(fixture.home_team_id, ()), fixture.kickoff_at
        )
        away_obs = select_pre_match_observation(
            observations_by_team.get(fixture.away_team_id, ()), fixture.kickoff_at
        )
        if home_obs is None or away_obs is None:
            continue
        cross_league = is_cross_league_encounter(
            fixture.home_country,
            fixture.away_country,
            fixture.competition_type,
            fixture.geographic_scope,
            fixture.competition_name,
        )
        matched.append(
            (
                fixture,
                ClubStrengthSnapshotInput(
                    provider_code=home_obs.provider_code,
                    observed_date=max(home_obs.observed_date, away_obs.observed_date),
                    source_updated_at=home_obs.source_updated_at or away_obs.source_updated_at,
                    home_overall=home_obs.overall_rating,
                    away_overall=away_obs.overall_rating,
                    home_attack=home_obs.attack_rating,
                    away_attack=away_obs.attack_rating,
                    home_defence=home_obs.defence_rating,
                    away_defence=away_obs.defence_rating,
                    home_global_rank=home_obs.global_rank,
                    away_global_rank=away_obs.global_rank,
                    cross_league=cross_league,
                ),
            )
        )

    total_fixtures = len(ordered)
    matched_count = len(matched)
    missing_count = total_fixtures - matched_count
    coverage_rate = round(matched_count / total_fixtures, 4) if total_fixtures else 0.0

    if matched_count < 4:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "promotion_eligible": False,
            "earliest_snapshot_date": (
                earliest_snapshot_date.isoformat() if earliest_snapshot_date else None
            ),
            "total_fixtures": total_fixtures,
            "matched_fixtures": matched_count,
            "missing_rating_fixtures": missing_count,
            "coverage_rate": coverage_rate,
            "eval_fixtures": 0,
            "cohorts": {
                name: {"baseline": {"n": 0}, "statsultra": {"n": 0}} for name in ALL_COHORTS
            },
        }

    split_idx = max(2, min(matched_count - 2, int(matched_count * train_fraction)))
    train_pairs = matched[:split_idx]
    eval_pairs = matched[split_idx:]

    training_rows = [
        ClubStrengthTrainingRowV1(
            features=fixture.features,
            strength=strength,
            home_goals=fixture.home_score,
            away_goals=fixture.away_score,
        )
        for fixture, strength in train_pairs
    ]
    learned_params = fit_club_strength_parameters(training_rows, base_parameters)
    baseline_model = TransferableGoalModelV1(base_parameters)
    shadow_model = ClubStrengthGoalModelV1(learned_params)

    cohort_base: dict[str, list[dict[str, float]]] = {name: [] for name in ALL_COHORTS}
    cohort_shadow: dict[str, list[dict[str, float]]] = {name: [] for name in ALL_COHORTS}
    all_base: list[dict[str, float]] = []
    all_shadow: list[dict[str, float]] = []
    upset_base: list[dict[str, float]] = []
    upset_shadow: list[dict[str, float]] = []

    for fixture, strength in eval_pairs:
        base_fc = baseline_model.forecast_features(fixture.features)
        shadow_fc = shadow_model.forecast_features(fixture.features, strength)

        b_row = _score_forecast(
            base_fc.markets.home_win,
            base_fc.markets.draw,
            base_fc.markets.away_win,
            base_fc.markets.over_2_5,
            base_fc.markets.both_teams_to_score,
            fixture.home_score,
            fixture.away_score,
        )
        s_row = _score_forecast(
            shadow_fc.markets.home_win,
            shadow_fc.markets.draw,
            shadow_fc.markets.away_win,
            shadow_fc.markets.over_2_5,
            shadow_fc.markets.both_teams_to_score,
            fixture.home_score,
            fixture.away_score,
        )
        all_base.append(b_row)
        all_shadow.append(s_row)

        # Upset: underdog by baseline probability won
        base_fav_home = base_fc.markets.home_win >= base_fc.markets.away_win
        if (base_fav_home and fixture.away_score > fixture.home_score) or (
            not base_fav_home and fixture.home_score > fixture.away_score
        ):
            upset_base.append(b_row)
            upset_shadow.append(s_row)

        for cohort in _cohorts_for_fixture(fixture, strength):
            cohort_base[cohort].append(b_row)
            cohort_shadow[cohort].append(s_row)

    base_overall = _aggregate_metrics(all_base)
    shadow_overall = _aggregate_metrics(all_shadow)
    enough_samples = len(eval_pairs) >= min_eval_matches
    improved = (
        enough_samples
        and isinstance(shadow_overall.get("log_loss"), float)
        and isinstance(base_overall.get("log_loss"), float)
        and shadow_overall["log_loss"] < base_overall["log_loss"]  # type: ignore[operator]
    )

    return {
        "status": "EVALUATED" if enough_samples else "INSUFFICIENT_HISTORY",
        "promotion_eligible": bool(improved),
        "earliest_snapshot_date": (
            earliest_snapshot_date.isoformat() if earliest_snapshot_date else None
        ),
        "total_fixtures": total_fixtures,
        "matched_fixtures": matched_count,
        "missing_rating_fixtures": missing_count,
        "coverage_rate": coverage_rate,
        "train_fixtures": len(train_pairs),
        "eval_fixtures": len(eval_pairs),
        "learned_parameters": learned_params.to_dict(),
        "overall": {"baseline": base_overall, "statsultra": shadow_overall},
        "upsets": {
            "baseline": _aggregate_metrics(upset_base),
            "statsultra": _aggregate_metrics(upset_shadow),
        },
        "cohorts": {
            name: {
                "baseline": _aggregate_metrics(cohort_base[name]),
                "statsultra": _aggregate_metrics(cohort_shadow[name]),
            }
            for name in ALL_COHORTS
        },
    }


def evaluate_current_season_club_strength(
    conn: psycopg.Connection,
    *,
    season_start: datetime,
    artifact_path: Path,
    provider_code: str = "statsultra",
    min_eval_matches: int = MIN_EVALUATION_MATCHES,
) -> dict[str, object]:
    """Load current-season finished fixtures and pre-match StatsUltra observations from DB."""
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    base_parameters = TransferableParametersV1(**artifact["parameters"])

    obs_rows = conn.execute(
        """
        SELECT provider_code, canonical_team_id, observed_date, source_updated_at, ingested_at,
               overall_rating, attack_rating, defence_rating, global_rank
        FROM football.club_strength_observations
        WHERE provider_code = %s AND canonical_team_id IS NOT NULL
        ORDER BY observed_date ASC
        """,
        (provider_code,),
    ).fetchall()

    observations_by_team: dict[UUID, list[ClubStrengthObservationRecord]] = {}
    for row in obs_rows:
        rec = ClubStrengthObservationRecord(*row)
        observations_by_team.setdefault(rec.canonical_team_id, []).append(rec)

    fixture_rows = conn.execute(
        """
        SELECT f.fixture_id, f.kickoff_at, f.competition_id, c.name, c.competition_type,
               c.geographic_scope, f.home_team_id, f.away_team_id,
               COALESCE(NULLIF(btrim(ht.origin_country), ''), NULLIF(btrim(ht.country), '')),
               COALESCE(NULLIF(btrim(at.origin_country), ''), NULLIF(btrim(at.country), '')),
               f.home_score, f.away_score
        FROM football.product_fixtures f
        JOIN football.product_competitions c ON c.competition_id = f.competition_id
        LEFT JOIN football.product_teams ht ON ht.team_id = f.home_team_id
        LEFT JOIN football.product_teams at ON at.team_id = f.away_team_id
        WHERE f.status = 'FINISHED'
          AND f.kickoff_at >= %s
          AND f.home_score IS NOT NULL
          AND f.away_score IS NOT NULL
          AND f.identity_status = 'VERIFIED'
        ORDER BY f.kickoff_at ASC, f.fixture_id ASC
        """,
        (season_start,),
    ).fetchall()

    history_rows = conn.execute(
        """
        SELECT fixture_id, kickoff_at, home_team_id, away_team_id,
               home_score, away_score, NULL::double precision, NULL::double precision
        FROM football.product_fixtures
        WHERE status = 'FINISHED'
          AND home_score IS NOT NULL
          AND away_score IS NOT NULL
          AND identity_status = 'VERIFIED'
        ORDER BY kickoff_at ASC, fixture_id ASC
        """
    ).fetchall()
    by_team_history: dict[UUID, list[FinishedMatch]] = {}
    for h_row in history_rows:
        match = FinishedMatch(*h_row)
        by_team_history.setdefault(match.home_team_id, []).append(match)
        by_team_history.setdefault(match.away_team_id, []).append(match)

    eval_fixtures: list[EvaluationFixtureRecord] = []
    for (
        fid,
        kickoff_at,
        comp_id,
        comp_name,
        comp_type,
        geo_scope,
        home_id,
        away_id,
        home_country,
        away_country,
        home_score,
        away_score,
    ) in fixture_rows:
        h_hist = [m for m in by_team_history.get(home_id, ()) if m.kickoff_at < kickoff_at]
        a_hist = [m for m in by_team_history.get(away_id, ()) if m.kickoff_at < kickoff_at]
        if len(h_hist) < MINIMUM_HISTORY_MATCHES or len(a_hist) < MINIMUM_HISTORY_MATCHES:
            continue
        features = MatchHistoryFeaturesV1(
            home=team_history_features(_team_history(h_hist[-MINIMUM_HISTORY_MATCHES:], home_id)),
            away=team_history_features(_team_history(a_hist[-MINIMUM_HISTORY_MATCHES:], away_id)),
        )
        eval_fixtures.append(
            EvaluationFixtureRecord(
                fixture_id=fid,
                kickoff_at=kickoff_at,
                competition_id=comp_id,
                competition_name=comp_name,
                competition_type=comp_type,
                geographic_scope=geo_scope,
                home_team_id=home_id,
                away_team_id=away_id,
                home_country=home_country,
                away_country=away_country,
                home_score=int(home_score),
                away_score=int(away_score),
                features=features,
            )
        )

    return evaluate_fixtures(
        eval_fixtures,
        observations_by_team,
        base_parameters,
        min_eval_matches=min_eval_matches,
    )
