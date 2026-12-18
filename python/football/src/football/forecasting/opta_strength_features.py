"""Gender-isolated Opta club & league strength features and women's readiness."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

import psycopg

from football.forecasting.club_strength_evaluation import (
    MIN_EVALUATION_MATCHES,
    ClubStrengthObservationRecord,
    EvaluationFixtureRecord,
    _aggregate_metrics,
    _score_forecast,
    is_cross_league_encounter,
    select_pre_match_observation,
)
from football.forecasting.club_strength_model import (
    ClubStrengthGoalModelV1,
    ClubStrengthSnapshotInput,
    ClubStrengthTrainingRowV1,
    fit_club_strength_parameters,
)
from football.forecasting.pitchapi_v3 import TransferableGoalModelV1, TransferableParametersV1
from football.providers.opta_power_rankings import OPTA_PROVIDER_CODE, OptaGender

SHADOW_EVALUATION_VARIANTS = (
    "baseline",
    "baseline_plus_opta_club",
    "baseline_plus_opta_league",
    "baseline_plus_statsultra_club",
    "baseline_plus_opta_and_statsultra_club",
    "baseline_plus_opta_club_and_league",
)


@dataclass(frozen=True, slots=True)
class LeagueStrengthObservationRecord:
    provider_code: str
    gender: OptaGender
    canonical_competition_id: UUID
    observed_date: date
    source_updated_at: datetime | None
    ingested_at: datetime
    average_rating: float
    top_10_average_rating: float | None
    top_5_average_rating: float | None
    league_rank: int | None
    club_count: int
    rating_source: str


def select_pre_kickoff_club_strength(
    observations: Sequence[ClubStrengthObservationRecord],
    *,
    gender: OptaGender,
    provider_code: str = OPTA_PROVIDER_CODE,
    kickoff_at: datetime,
) -> ClubStrengthObservationRecord | None:
    """Return latest club-strength observation matching gender, provider, and pre-kickoff."""
    return select_pre_match_observation(
        observations,
        kickoff_at,
        gender=gender,
        provider_code=provider_code,
    )


def select_pre_kickoff_league_strength(
    observations: Sequence[LeagueStrengthObservationRecord],
    *,
    gender: OptaGender,
    provider_code: str = OPTA_PROVIDER_CODE,
    kickoff_at: datetime,
    prefer_source_reported: bool = True,
) -> LeagueStrengthObservationRecord | None:
    """Return latest league-strength observation matching gender, provider, and pre-kickoff."""
    kickoff_utc = kickoff_at.astimezone(UTC) if kickoff_at.tzinfo is not None else kickoff_at
    kickoff_date = kickoff_utc.date()
    eligible = [
        obs
        for obs in observations
        if obs.gender == gender
        and obs.provider_code == provider_code
        and obs.observed_date < kickoff_date
        and obs.ingested_at < kickoff_at
        and (obs.source_updated_at is None or obs.source_updated_at < kickoff_at)
    ]
    if not eligible:
        return None
    return max(
        eligible,
        key=lambda obs: (
            obs.observed_date,
            1 if (prefer_source_reported and obs.rating_source == "source_reported") else 0,
            obs.source_updated_at or obs.ingested_at,
        ),
    )


def evaluate_opta_and_statsultra_variants_by_gender(
    *,
    gender: OptaGender,
    fixtures: Sequence[EvaluationFixtureRecord],
    club_observations_by_team: Mapping[UUID, Sequence[ClubStrengthObservationRecord]],
    league_observations_by_comp: Mapping[UUID, Sequence[LeagueStrengthObservationRecord]],
    base_parameters: TransferableParametersV1,
    train_fraction: float = 0.5,
    min_eval_matches: int = MIN_EVALUATION_MATCHES,
) -> dict[str, object]:
    """Evaluate all 6 required strength variants independently for one gender cohort."""
    ordered = sorted(fixtures, key=lambda f: (f.kickoff_at, str(f.fixture_id)))
    total_fixtures = len(ordered)
    if total_fixtures < 4:
        return {
            "gender": gender,
            "status": "INSUFFICIENT_EVIDENCE",
            "reason": (
                f"Only {total_fixtures} fixtures available; "
                f"minimum {min_eval_matches} required."
            ),
            "total_fixtures": total_fixtures,
            "eval_fixtures": 0,
            "variants": {},
        }

    split_idx = max(2, min(total_fixtures - 2, int(total_fixtures * train_fraction)))
    train_fixtures = ordered[:split_idx]
    eval_fixtures = ordered[split_idx:]
    baseline_model = TransferableGoalModelV1(base_parameters)

    variant_results: dict[str, object] = {}
    for variant in SHADOW_EVALUATION_VARIANTS:
        if variant == "baseline":
            scores = [
                _score_forecast(
                    *(
                        lambda fc: (
                            fc.markets.home_win,
                            fc.markets.draw,
                            fc.markets.away_win,
                            fc.markets.over_2_5,
                            fc.markets.both_teams_to_score,
                            f.home_score,
                            f.away_score,
                        )
                    )(baseline_model.forecast_features(f.features))
                )
                for f in eval_fixtures
            ]
            variant_results[variant] = {
                "status": (
                    "SUCCEEDED" if len(scores) >= min_eval_matches else "INSUFFICIENT_EVIDENCE"
                ),
                "matched_eval_fixtures": len(scores),
                "metrics": _aggregate_metrics(scores),
            }
            continue

        train_rows: list[ClubStrengthTrainingRowV1] = []
        for f in train_fixtures:
            s_input = _build_variant_input(
                variant=variant,
                gender=gender,
                fixture=f,
                club_obs=club_observations_by_team,
                league_obs=league_observations_by_comp,
            )
            if s_input is not None:
                train_rows.append(
                    ClubStrengthTrainingRowV1(
                        features=f.features,
                        strength=s_input,
                        home_goals=f.home_score,
                        away_goals=f.away_score,
                    )
                )

        if len(train_rows) < 2:
            variant_results[variant] = {
                "status": "INSUFFICIENT_EVIDENCE",
                "matched_train_fixtures": len(train_rows),
                "matched_eval_fixtures": 0,
                "metrics": _aggregate_metrics([]),
            }
            continue

        params = fit_club_strength_parameters(train_rows, base_parameters)
        model = ClubStrengthGoalModelV1(params)
        scores = []
        for f in eval_fixtures:
            s_input = _build_variant_input(
                variant=variant,
                gender=gender,
                fixture=f,
                club_obs=club_observations_by_team,
                league_obs=league_observations_by_comp,
            )
            if s_input is None:
                continue
            fc = model.forecast_features(f.features, s_input)
            scores.append(
                _score_forecast(
                    fc.markets.home_win,
                    fc.markets.draw,
                    fc.markets.away_win,
                    fc.markets.over_2_5,
                    fc.markets.both_teams_to_score,
                    f.home_score,
                    f.away_score,
                )
            )

        variant_results[variant] = {
            "status": "SUCCEEDED" if len(scores) >= min_eval_matches else "INSUFFICIENT_EVIDENCE",
            "matched_train_fixtures": len(train_rows),
            "matched_eval_fixtures": len(scores),
            "metrics": _aggregate_metrics(scores),
        }

    overall_status = (
        "SUCCEEDED"
        if len(eval_fixtures) >= min_eval_matches
        else "INSUFFICIENT_EVIDENCE"
    )
    return {
        "gender": gender,
        "status": overall_status,
        "min_eval_matches": min_eval_matches,
        "total_fixtures": total_fixtures,
        "eval_fixtures": len(eval_fixtures),
        "variants": variant_results,
    }


def _build_variant_input(
    *,
    variant: str,
    gender: OptaGender,
    fixture: EvaluationFixtureRecord,
    club_obs: Mapping[UUID, Sequence[ClubStrengthObservationRecord]],
    league_obs: Mapping[UUID, Sequence[LeagueStrengthObservationRecord]],
) -> ClubStrengthSnapshotInput | None:
    cross_league = is_cross_league_encounter(
        fixture.home_country,
        fixture.away_country,
        fixture.competition_type,
        fixture.geographic_scope,
        fixture.competition_name,
    )
    opta_h = select_pre_kickoff_club_strength(
        club_obs.get(fixture.home_team_id, ()),
        gender=gender,
        provider_code=OPTA_PROVIDER_CODE,
        kickoff_at=fixture.kickoff_at,
    )
    opta_a = select_pre_kickoff_club_strength(
        club_obs.get(fixture.away_team_id, ()),
        gender=gender,
        provider_code=OPTA_PROVIDER_CODE,
        kickoff_at=fixture.kickoff_at,
    )
    su_h = (
        select_pre_kickoff_club_strength(
            club_obs.get(fixture.home_team_id, ()),
            gender=gender,
            provider_code="statsultra",
            kickoff_at=fixture.kickoff_at,
        )
        if gender == "MEN"
        else None
    )
    su_a = (
        select_pre_kickoff_club_strength(
            club_obs.get(fixture.away_team_id, ()),
            gender=gender,
            provider_code="statsultra",
            kickoff_at=fixture.kickoff_at,
        )
        if gender == "MEN"
        else None
    )
    lg = select_pre_kickoff_league_strength(
        league_obs.get(fixture.competition_id, ()),
        gender=gender,
        provider_code=OPTA_PROVIDER_CODE,
        kickoff_at=fixture.kickoff_at,
    )
    return _assemble_variant_snapshot(
        variant=variant,
        gender=gender,
        cross_league=cross_league,
        opta_h=opta_h,
        opta_a=opta_a,
        su_h=su_h,
        su_a=su_a,
        lg=lg,
    )


def _assemble_variant_snapshot(
    *,
    variant: str,
    gender: OptaGender,
    cross_league: bool,
    opta_h: ClubStrengthObservationRecord | None,
    opta_a: ClubStrengthObservationRecord | None,
    su_h: ClubStrengthObservationRecord | None,
    su_a: ClubStrengthObservationRecord | None,
    lg: LeagueStrengthObservationRecord | None,
) -> ClubStrengthSnapshotInput | None:
    if variant == "baseline_plus_opta_club":
        return _opta_club_input(gender, cross_league, opta_h, opta_a, lg=None)
    if variant == "baseline_plus_opta_league":
        return _opta_league_input(gender, cross_league, lg)
    if variant == "baseline_plus_statsultra_club":
        return _statsultra_club_input(gender, cross_league, su_h, su_a)
    if variant == "baseline_plus_opta_and_statsultra_club":
        return _combined_club_input(gender, cross_league, opta_h, opta_a, su_h, su_a)
    if variant == "baseline_plus_opta_club_and_league":
        return (
            _opta_club_input(gender, cross_league, opta_h, opta_a, lg=lg)
            if lg is not None
            else None
        )
    return None


def _opta_club_input(
    gender: OptaGender,
    cross_league: bool,
    opta_h: ClubStrengthObservationRecord | None,
    opta_a: ClubStrengthObservationRecord | None,
    *,
    lg: LeagueStrengthObservationRecord | None,
) -> ClubStrengthSnapshotInput | None:
    if opta_h is None or opta_a is None:
        return None
    return ClubStrengthSnapshotInput(
        provider_code=OPTA_PROVIDER_CODE,
        observed_date=max(opta_h.observed_date, opta_a.observed_date),
        source_updated_at=opta_h.source_updated_at or opta_a.source_updated_at,
        home_overall=opta_h.overall_rating,
        away_overall=opta_a.overall_rating,
        cross_league=cross_league,
        gender=gender,
        home_league_rating=lg.average_rating if lg else None,
        away_league_rating=lg.average_rating if lg else None,
    )


def _opta_league_input(
    gender: OptaGender,
    cross_league: bool,
    lg: LeagueStrengthObservationRecord | None,
) -> ClubStrengthSnapshotInput | None:
    if lg is None:
        return None
    return ClubStrengthSnapshotInput(
        provider_code=OPTA_PROVIDER_CODE,
        observed_date=lg.observed_date,
        source_updated_at=lg.source_updated_at,
        home_overall=50.0,
        away_overall=50.0,
        cross_league=cross_league,
        gender=gender,
        home_league_rating=lg.average_rating,
        away_league_rating=lg.average_rating,
    )


def _statsultra_club_input(
    gender: OptaGender,
    cross_league: bool,
    su_h: ClubStrengthObservationRecord | None,
    su_a: ClubStrengthObservationRecord | None,
) -> ClubStrengthSnapshotInput | None:
    if su_h is None or su_a is None:
        return None
    return ClubStrengthSnapshotInput(
        provider_code="statsultra",
        observed_date=max(su_h.observed_date, su_a.observed_date),
        source_updated_at=su_h.source_updated_at or su_a.source_updated_at,
        home_overall=su_h.overall_rating,
        away_overall=su_a.overall_rating,
        home_attack=su_h.attack_rating,
        away_attack=su_a.attack_rating,
        home_defence=su_h.defence_rating,
        away_defence=su_a.defence_rating,
        cross_league=cross_league,
        gender=gender,
    )


def _combined_club_input(
    gender: OptaGender,
    cross_league: bool,
    opta_h: ClubStrengthObservationRecord | None,
    opta_a: ClubStrengthObservationRecord | None,
    su_h: ClubStrengthObservationRecord | None,
    su_a: ClubStrengthObservationRecord | None,
) -> ClubStrengthSnapshotInput | None:
    if opta_h is None or opta_a is None or su_h is None or su_a is None:
        return None
    return ClubStrengthSnapshotInput(
        provider_code="opta+statsultra",
        observed_date=max(opta_h.observed_date, su_h.observed_date),
        source_updated_at=opta_h.source_updated_at or su_h.source_updated_at,
        home_overall=(opta_h.overall_rating + su_h.overall_rating) / 2.0,
        away_overall=(opta_a.overall_rating + su_a.overall_rating) / 2.0,
        home_attack=su_h.attack_rating,
        away_attack=su_a.attack_rating,
        home_defence=su_h.defence_rating,
        away_defence=su_a.defence_rating,
        cross_league=cross_league,
        gender=gender,
    )


def load_opta_club_observations(
    conn: psycopg.Connection, *, gender: OptaGender
) -> dict[UUID, list[ClubStrengthObservationRecord]]:
    """Load pre-resolved Opta club observations from the gender-dedicated Opta table."""
    table = (
        "football.opta_men_club_rankings"
        if gender == "MEN"
        else "football.opta_women_club_rankings"
    )
    rows = conn.execute(
        f"""
        SELECT canonical_team_id, observed_date, source_updated_at, ingested_at,
               current_rating, global_rank
        FROM {table}
        WHERE canonical_team_id IS NOT NULL
          AND mapping_status = 'MATCHED'
        ORDER BY observed_date ASC
        """
    ).fetchall()
    by_team: dict[UUID, list[ClubStrengthObservationRecord]] = {}
    for tid, obs_date, upd_at, ing_at, rating, rank in rows:
        by_team.setdefault(tid, []).append(
            ClubStrengthObservationRecord(
                provider_code=OPTA_PROVIDER_CODE,
                canonical_team_id=tid,
                observed_date=obs_date,
                source_updated_at=upd_at,
                ingested_at=ing_at,
                overall_rating=float(rating),
                attack_rating=None,
                defence_rating=None,
                global_rank=int(rank),
                gender=gender,
            )
        )
    return by_team


def load_opta_league_observations(
    conn: psycopg.Connection, *, gender: OptaGender
) -> dict[UUID, list[LeagueStrengthObservationRecord]]:
    """Load pre-resolved Opta league observations from the gender-dedicated Opta table."""
    table = (
        "football.opta_men_league_rankings"
        if gender == "MEN"
        else "football.opta_women_league_rankings"
    )
    rows = conn.execute(
        f"""
        SELECT canonical_competition_id, observed_date, source_updated_at, ingested_at,
               season_average_rating, top_10_rating, top_5_rating, global_rank,
               league_size, rating_source
        FROM {table}
        WHERE canonical_competition_id IS NOT NULL
          AND mapping_status = 'MATCHED'
        ORDER BY observed_date ASC
        """
    ).fetchall()
    by_comp: dict[UUID, list[LeagueStrengthObservationRecord]] = {}
    for cid, obs_date, upd_at, ing_at, avg_r, top10, top5, rank, size, r_src in rows:
        by_comp.setdefault(cid, []).append(
            LeagueStrengthObservationRecord(
                provider_code=OPTA_PROVIDER_CODE,
                gender=gender,
                canonical_competition_id=cid,
                observed_date=obs_date,
                source_updated_at=upd_at,
                ingested_at=ing_at,
                average_rating=float(avg_r),
                top_10_average_rating=float(top10) if top10 is not None else None,
                top_5_average_rating=float(top5) if top5 is not None else None,
                league_rank=int(rank) if rank is not None else None,
                club_count=int(size),
                rating_source=str(r_src),
            )
        )
    return by_comp


def audit_womens_prediction_readiness(conn: psycopg.Connection) -> dict[str, object]:
    """Read-only audit of MatchForge's end-to-end women's football data and pipeline readiness."""
    women_comps = int(
        conn.execute(
            """
            SELECT count(DISTINCT competition_id)
            FROM football.competition_observations
            WHERE upper(coalesce(gender, '')) IN ('WOMEN', 'FEMALE')
            """
        ).fetchone()[0]
    )
    women_teams = int(
        conn.execute(
            """
            SELECT count(DISTINCT team_id)
            FROM football.team_observations
            WHERE upper(coalesce(gender, '')) IN ('WOMEN', 'FEMALE')
            """
        ).fetchone()[0]
    )
    women_fixtures = int(
        conn.execute(
            """
            SELECT count(DISTINCT m.id)
            FROM football.matches m
            WHERE EXISTS (
                SELECT 1 FROM football.competition_observations co
                WHERE co.competition_id = m.competition_id
                  AND upper(coalesce(co.gender, '')) IN ('WOMEN', 'FEMALE')
            )
            """
        ).fetchone()[0]
    )
    women_opta_clubs = int(
        conn.execute("SELECT count(*) FROM football.opta_women_club_rankings").fetchone()[0]
    )
    women_opta_leagues = int(
        conn.execute("SELECT count(*) FROM football.opta_women_league_rankings").fetchone()[0]
    )

    blockers: list[str] = []
    if women_comps == 0:
        blockers.append(
            "No canonical women's competitions recorded in football.competition_observations."
        )
    if women_teams == 0:
        blockers.append("No canonical women's teams recorded in football.team_observations.")
    if women_fixtures < MIN_EVALUATION_MATCHES:
        blockers.append(
            f"Only {women_fixtures} women's matches in football.matches "
            f"(minimum {MIN_EVALUATION_MATCHES} required for evaluation)."
        )
    if women_opta_clubs == 0:
        blockers.append("Opta women's club rankings not yet ingested.")

    return {
        "women_competitions": women_comps,
        "women_teams": women_teams,
        "women_matches": women_fixtures,
        "women_opta_club_observations": women_opta_clubs,
        "women_opta_league_observations": women_opta_leagues,
        "ready_for_production_predictions": len(blockers) == 0,
        "blockers": blockers,
    }
