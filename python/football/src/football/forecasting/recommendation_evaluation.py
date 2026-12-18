from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

_Z_95 = 1.959963984540054


@dataclass(frozen=True, slots=True)
class ProvenanceReport:
    market_diversity_count: int
    independent_source_count: int
    unknown_provenance_count: int
    single_source_dominated: bool


@dataclass(frozen=True, slots=True)
class ClusteredWinRateCI:
    recommendations: int
    unique_fixtures: int
    wins: int
    win_rate_pct: float
    ci_low_pct: float
    ci_high_pct: float


@dataclass(frozen=True, slots=True)
class FixtureExposureReport:
    multi_pick_fixtures: int
    both_win: int
    one_win: int
    both_loss: int
    expected_both_loss_independent: float
    both_loss_excess_ratio: float
    single_source_fixtures: int


@dataclass(frozen=True, slots=True)
class OddsQuote:
    fixture_id: str
    market_id: str
    selection_key: str
    settlement_period: str
    decimal_odds: float
    provider: str
    observed_at: datetime
    complete_market_odds: tuple[float, ...] | None = None


@dataclass(frozen=True, slots=True)
class SettlementProbabilities:
    full_win: float
    full_loss: float
    half_win: float = 0.0
    half_loss: float = 0.0
    push: float = 0.0


@dataclass(frozen=True, slots=True)
class MarketValueResult:
    available: bool
    reason: str | None = None
    provider: str | None = None
    decimal_odds: float | None = None
    implied_probability: float | None = None
    is_devigged: bool = False
    probability_edge: float | None = None
    expected_value: float | None = None
    realized_return: float | None = None


@dataclass(frozen=True, slots=True)
class ReconciledReport:
    calendar_days: int
    active_matchdays: int
    zero_recommendation_dates: tuple[str, ...]
    standard_recs: int
    standard_wins: int
    standard_losses: int
    standard_win_rate_pct: float
    opf_recs: int
    opf_wins: int
    opf_losses: int
    opf_win_rate_pct: float
    paired_fixtures: int
    paired_standard_rec_win_rate_pct: float
    paired_opf_rec_win_rate_pct: float
    paired_standard_fixture_win_pct: float
    paired_opf_fixture_win_pct: float


def feature_group_of(market_id: str) -> str:
    mid = market_id.strip().upper()
    if mid.startswith("TOTAL_GOALS_") or mid in (
        "EXACT_TOTAL_GOALS",
        "GOAL_RANGE",
        "ODD_EVEN_GOALS",
    ):
        return "TOTAL_GOALS"
    if mid in ("BTTS", "SCORING_TEAMS"):
        return "BTTS"
    if mid in (
        "RESULT_1X2",
        "DOUBLE_CHANCE",
        "DRAW_NO_BET",
        "HOME_NO_BET",
        "AWAY_NO_BET",
        "WINNING_MARGIN",
    ):
        return "MATCH_RESULT"
    if mid in (
        "TEAM_GOALS",
        "TEAM_TO_SCORE",
        "TEAM_EXACT_GOALS",
        "TEAM_GOAL_RANGE",
        "CLEAN_SHEET",
        "WIN_TO_NIL",
    ):
        return "TEAM_GOALS"
    if mid in ("ASIAN_GOAL_HANDICAP", "EUROPEAN_GOAL_HANDICAP"):
        return "HANDICAP"
    return mid


def summarize_fixture_provenance(candidates: Sequence[Mapping[str, Any]]) -> ProvenanceReport:
    """Distinguish market diversity from genuine independent prediction sources."""
    if not candidates:
        return ProvenanceReport(0, 0, 0, False)
    families: set[str] = set()
    sources: set[str] = set()
    unknown_count = 0

    for cand in candidates:
        families.add(feature_group_of(str(cand.get("market_id", ""))))
        mid = str(cand.get("model_id", "") or "").strip()
        mver = str(cand.get("model_version", "") or "").strip()
        if not mid or not mver:
            unknown_count += 1
            continue
        sources.add(f"{mid.upper()}|{mver}")

    ind = len(sources)
    return ProvenanceReport(
        market_diversity_count=len(families),
        independent_source_count=ind,
        unknown_provenance_count=unknown_count,
        single_source_dominated=ind <= 1 and len(candidates) > 1,
    )


def fixture_clustered_win_rate_ci(
    fixture_outcomes: Sequence[tuple[int, int]],
    *,
    z: float = _Z_95,
) -> ClusteredWinRateCI:
    """Compute win rate and 95% CI using ratio-estimator cluster variance by canonical fixture."""
    k = len(fixture_outcomes)
    tot_w = sum(w for w, _ in fixture_outcomes)
    tot_n = sum(n for _, n in fixture_outcomes)
    if k == 0 or tot_n == 0:
        return ClusteredWinRateCI(0, 0, 0, 0.0, 0.0, 0.0)
    p_hat = tot_w / tot_n
    if k == 1:
        return ClusteredWinRateCI(tot_n, 1, tot_w, p_hat * 100.0, 0.0, 100.0)
    ss = sum((w - p_hat * n) ** 2 for w, n in fixture_outcomes)
    se = math.sqrt((k / (k - 1)) * ss) / tot_n
    return ClusteredWinRateCI(
        recommendations=tot_n,
        unique_fixtures=k,
        wins=tot_w,
        win_rate_pct=p_hat * 100.0,
        ci_low_pct=max(0.0, p_hat - z * se) * 100.0,
        ci_high_pct=min(1.0, p_hat + z * se) * 100.0,
    )


def select_standard_revised(fixture: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    cands = [
        c
        for c in fixture.get("candidates", ())
        if c.get("odds_eligible", c.get("oddsrelay_eligible")) and c.get("alignment", {}).get("eligible")
    ]
    cands.sort(
        key=lambda c: (
            -float(c["probability"]),
            -float(c["alignment"]["final_alignment_score"]),
            str(c["market_id"]),
            str(c["selection_key"]),
        )
    )
    if not cands:
        return []
    chosen = [cands[0]]
    if len(cands) > 1:
        first, second = cands[0], cands[1]
        if second.get("corr_group") == first.get("corr_group"):
            for cand in cands[2:]:
                if (
                    cand.get("corr_group") != first.get("corr_group")
                    and float(cand["probability"]) >= float(second["probability"]) - 0.05
                ):
                    second = cand
                    break
        chosen.append(second)
    return chosen


def analyze_fixture_exposure(fixtures: Sequence[Mapping[str, Any]]) -> FixtureExposureReport:
    """Measure same-fixture multi-pick concentration and joint-loss clustering."""
    both_win = one_win = both_loss = single_source = 0
    for fx in fixtures:
        picks = select_standard_revised(fx)
        if len(picks) != 2:
            continue
        prov = summarize_fixture_provenance(picks)
        if prov.single_source_dominated:
            single_source += 1
        wins = sum(1 for p in picks if p.get("settlement") == "FULL_WIN")
        if wins == 2:
            both_win += 1
        elif wins == 1:
            one_win += 1
        else:
            both_loss += 1

    n2 = both_win + one_win + both_loss
    if n2 == 0:
        return FixtureExposureReport(0, 0, 0, 0, 0.0, 0.0, 0)
    p_marg = (2 * both_win + one_win) / (2 * n2)
    exp_both_loss = n2 * ((1.0 - p_marg) ** 2)
    ratio = (both_loss / exp_both_loss) if exp_both_loss > 0 else 0.0
    return FixtureExposureReport(
        multi_pick_fixtures=n2,
        both_win=both_win,
        one_win=one_win,
        both_loss=both_loss,
        expected_both_loss_independent=exp_both_loss,
        both_loss_excess_ratio=ratio,
        single_source_fixtures=single_source,
    )


def evaluate_market_value(
    *,
    fixture_id: str,
    market_id: str,
    selection_key: str,
    settlement_period: str,
    estimated_probability: float,
    quote: OddsQuote | None,
    decision_at: datetime,
    kickoff_at: datetime,
    max_staleness_seconds: int = 21600,
    settlement_probs: SettlementProbabilities | None = None,
    realized_settlement: str | None = None,
) -> MarketValueResult:
    """Evaluate implied probability and expected value using exact, fresh, pre-kickoff odds."""
    if quote is None:
        return MarketValueResult(available=False, reason="ODDS_UNAVAILABLE")
    if (
        quote.fixture_id != fixture_id
        or quote.market_id.upper() != market_id.upper()
        or quote.selection_key.upper() != selection_key.upper()
        or quote.settlement_period.upper() != settlement_period.upper()
    ):
        return MarketValueResult(available=False, reason="ODDS_SELECTION_MISMATCH")
    if quote.decimal_odds <= 1.0 or not math.isfinite(quote.decimal_odds):
        return MarketValueResult(available=False, reason="INVALID_DECIMAL_ODDS")
    if quote.observed_at > kickoff_at or decision_at > kickoff_at:
        return MarketValueResult(available=False, reason="POST_KICKOFF_TIMESTAMP")
    if (decision_at - quote.observed_at).total_seconds() > max_staleness_seconds:
        return MarketValueResult(available=False, reason="STALE_ODDS")

    implied, is_devigged = _compute_implied_probability(quote)
    if settlement_probs is not None:
        ev = (
            settlement_probs.full_win * (quote.decimal_odds - 1.0)
            + settlement_probs.half_win * 0.5 * (quote.decimal_odds - 1.0)
            - settlement_probs.half_loss * 0.5
            - settlement_probs.full_loss
        )
    else:
        ev = (estimated_probability * quote.decimal_odds) - 1.0

    realized = _realized_unit_return(quote.decimal_odds, realized_settlement)
    return MarketValueResult(
        available=True,
        provider=quote.provider,
        decimal_odds=quote.decimal_odds,
        implied_probability=implied,
        is_devigged=is_devigged,
        probability_edge=estimated_probability - implied,
        expected_value=ev,
        realized_return=realized,
    )


def _compute_implied_probability(quote: OddsQuote) -> tuple[float, bool]:
    raw_implied = 1.0 / quote.decimal_odds
    if (
        quote.complete_market_odds
        and len(quote.complete_market_odds) >= 2
        and all(o > 1.0 and math.isfinite(o) for o in quote.complete_market_odds)
    ):
        overround = sum(1.0 / o for o in quote.complete_market_odds)
        if overround > 0:
            return raw_implied / overround, True
    return raw_implied, False


def _realized_unit_return(decimal_odds: float, settlement: str | None) -> float | None:
    if settlement is None:
        return None
    mapping = {
        "FULL_WIN": decimal_odds - 1.0,
        "HALF_WIN": 0.5 * (decimal_odds - 1.0),
        "PUSH": 0.0,
        "VOID": 0.0,
        "HALF_LOSS": -0.5,
        "FULL_LOSS": -1.0,
    }
    return mapping.get(settlement)


def _split_of(day: str, dev_end: str, val_end: str, holdout_end: str) -> str:
    if day <= dev_end:
        return "DEV"
    if day <= val_end:
        return "VAL"
    if day <= holdout_end:
        return "HOLDOUT"
    return "DEC12_16"


def _select_opf_day(
    day_fixtures: Sequence[Mapping[str, Any]],
    *,
    mode: str,
    prior_feat_stats: Mapping[str, tuple[int, int]],
    min_feature_samples: int,
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    pools: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for fx in day_fixtures:
        for cand in fx.get("candidates", ()):
            if not (cand.get("odds_eligible", cand.get("oddsrelay_eligible")) and cand.get("alignment", {}).get("eligible")):
                continue
            fk = feature_group_of(str(cand["market_id"]))
            prob = float(cand["probability"])
            if not _passes_strategy_filter(mode, fk, prob, prior_feat_stats, min_feature_samples):
                continue
            pools[fk].append(
                (
                    -prob,
                    -float(cand["alignment"]["final_alignment_score"]),
                    str(fx["kickoff_at"]),
                    str(fx["fixture_id"]),
                    str(cand["market_id"]),
                    str(cand["selection_key"]),
                    fx,
                    cand,
                )
            )
    picks: list[tuple[Any, ...]] = []
    for fk in sorted(pools):
        pool = pools[fk]
        pool.sort()
        picks.append(pool[0])
    if mode == "E_STRONGEST_ACROSS_FEATURES":
        picks.sort()
        picks = picks[:3]
    return [(item[6], item[7]) for item in picks]


def _passes_strategy_filter(
    mode: str,
    feature_key: str,
    prob: float,
    prior_feat_stats: Mapping[str, tuple[int, int]],
    min_feature_samples: int,
) -> bool:
    if mode == "B_ONE_PICK_PER_FEATURE":
        return True
    if mode == "E_STRONGEST_ACROSS_FEATURES":
        return prob >= 0.90
    if mode == "F_FEATURE_THRESHOLDS":
        min_p = (
            0.90
            if feature_key in ("TOTAL_GOALS", "BTTS")
            else (0.85 if feature_key == "MATCH_RESULT" else 0.80)
        )
        return prob >= min_p
    wins, total = prior_feat_stats.get(feature_key, (0, 0))
    sufficient = total >= min_feature_samples and (wins / total) >= 0.85
    if mode == "D_BEST_FEATURES_ONLY":
        return sufficient
    if mode == "C_PERFORMANCE_AWARE":
        return True if sufficient else prob >= 0.92
    return True


def _evaluate_split_mode(
    by_day: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    mode: str,
    prior_arg: Mapping[str, tuple[int, int]],
    min_feature_samples: int,
) -> ClusteredWinRateCI:
    fx_outcomes: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for day in sorted(by_day):
        if mode == "A_STANDARD":
            for fx in by_day[day]:
                for pick in select_standard_revised(fx):
                    fx_outcomes[str(fx["fixture_id"])][1] += 1
                    if pick.get("settlement") == "FULL_WIN":
                        fx_outcomes[str(fx["fixture_id"])][0] += 1
        else:
            for fx, pick in _select_opf_day(
                by_day[day],
                mode=mode,
                prior_feat_stats=prior_arg,
                min_feature_samples=min_feature_samples,
            ):
                fx_outcomes[str(fx["fixture_id"])][1] += 1
                if pick.get("settlement") == "FULL_WIN":
                    fx_outcomes[str(fx["fixture_id"])][0] += 1
    return fixture_clustered_win_rate_ci([(v[0], v[1]) for v in fx_outcomes.values()])


def evaluate_strategies_chronological(
    fixtures: Sequence[Mapping[str, Any]],
    *,
    dev_end: str = "2026-11-18",
    val_end: str = "2026-12-04",
    holdout_end: str = "2026-12-11",
    min_feature_samples: int = 20,
) -> dict[str, dict[str, ClusteredWinRateCI]]:
    """Evaluate Strategies A-F across chronological splits using strictly prior feature stats."""
    splits: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for fx in fixtures:
        splits[_split_of(str(fx["match_day"]), dev_end, val_end, holdout_end)].append(fx)

    prior_stats: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    dev_by_day: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for fx in splits["DEV"]:
        dev_by_day[str(fx["match_day"])].append(fx)
    for day in sorted(dev_by_day):
        for _, cand in _select_opf_day(
            dev_by_day[day],
            mode="B_ONE_PICK_PER_FEATURE",
            prior_feat_stats={},
            min_feature_samples=min_feature_samples,
        ):
            fk = feature_group_of(str(cand["market_id"]))
            prior_stats[fk][1] += 1
            if cand.get("settlement") == "FULL_WIN":
                prior_stats[fk][0] += 1
    frozen_prior = {k: (v[0], v[1]) for k, v in prior_stats.items()}

    modes = (
        "A_STANDARD",
        "B_ONE_PICK_PER_FEATURE",
        "C_PERFORMANCE_AWARE",
        "D_BEST_FEATURES_ONLY",
        "E_STRONGEST_ACROSS_FEATURES",
        "F_FEATURE_THRESHOLDS",
    )
    results: dict[str, dict[str, ClusteredWinRateCI]] = {}
    for split_name in ("DEV", "VAL", "HOLDOUT", "DEC12_16"):
        by_day: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for fx in splits[split_name]:
            by_day[str(fx["match_day"])].append(fx)
        prior_arg = {} if split_name == "DEV" else frozen_prior
        results[split_name] = {
            mode: _evaluate_split_mode(
                by_day,
                mode=mode,
                prior_arg=prior_arg,
                min_feature_samples=min_feature_samples,
            )
            for mode in modes
        }
    return results


def reconcile_historical_report(
    fixtures: Sequence[Mapping[str, Any]],
    *,
    start_day: str = "2026-10-04",
    end_day: str = "2026-12-16",
) -> ReconciledReport:
    """Reconcile daily counts, zero-recommendation dates, and paired-fixture comparisons."""
    s_date = date.fromisoformat(start_day)
    e_date = date.fromisoformat(end_day)
    all_days = [(s_date + timedelta(days=i)).isoformat() for i in range((e_date - s_date).days + 1)]

    by_day: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for fx in fixtures:
        by_day[str(fx["match_day"])].append(fx)

    std_by_fx: dict[str, list[Mapping[str, Any]]] = {}
    opf_by_fx: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    zero_days: list[str] = []
    std_counts: Counter[str] = Counter()
    opf_counts: Counter[str] = Counter()

    for day in all_days:
        day_std_recs = 0
        for fx in by_day[day]:
            picks = select_standard_revised(fx)
            if picks:
                std_by_fx[str(fx["fixture_id"])] = picks
                day_std_recs += len(picks)
                for p in picks:
                    std_counts[str(p["settlement"])] += 1
        opf_picks = _select_opf_day(
            by_day[day],
            mode="B_ONE_PICK_PER_FEATURE",
            prior_feat_stats={},
            min_feature_samples=20,
        )
        for fx, pick in opf_picks:
            opf_by_fx[str(fx["fixture_id"])].append(pick)
            opf_counts[str(pick["settlement"])] += 1
        if day_std_recs == 0 and not opf_picks:
            zero_days.append(day)

    paired_ids = sorted(set(std_by_fx) & set(opf_by_fx))
    p_std_w = sum(
        1 for fid in paired_ids for p in std_by_fx[fid] if p.get("settlement") == "FULL_WIN"
    )
    p_std_n = sum(len(std_by_fx[fid]) for fid in paired_ids)
    p_opf_w = sum(
        1 for fid in paired_ids for p in opf_by_fx[fid] if p.get("settlement") == "FULL_WIN"
    )
    p_opf_n = sum(len(opf_by_fx[fid]) for fid in paired_ids)

    p_std_fx = (
        sum(
            sum(1 for p in std_by_fx[fid] if p.get("settlement") == "FULL_WIN")
            / len(std_by_fx[fid])
            for fid in paired_ids
        )
        / len(paired_ids)
        * 100.0
        if paired_ids
        else 0.0
    )
    p_opf_fx = (
        sum(
            sum(1 for p in opf_by_fx[fid] if p.get("settlement") == "FULL_WIN")
            / len(opf_by_fx[fid])
            for fid in paired_ids
        )
        / len(paired_ids)
        * 100.0
        if paired_ids
        else 0.0
    )

    std_w, std_l = std_counts["FULL_WIN"], std_counts["FULL_LOSS"]
    opf_w, opf_l = opf_counts["FULL_WIN"], opf_counts["FULL_LOSS"]
    return ReconciledReport(
        calendar_days=len(all_days),
        active_matchdays=len(all_days) - len(zero_days),
        zero_recommendation_dates=tuple(zero_days),
        standard_recs=std_w + std_l,
        standard_wins=std_w,
        standard_losses=std_l,
        standard_win_rate_pct=(std_w / (std_w + std_l) * 100.0) if (std_w + std_l) else 0.0,
        opf_recs=opf_w + opf_l,
        opf_wins=opf_w,
        opf_losses=opf_l,
        opf_win_rate_pct=(opf_w / (opf_w + opf_l) * 100.0) if (opf_w + opf_l) else 0.0,
        paired_fixtures=len(paired_ids),
        paired_standard_rec_win_rate_pct=(p_std_w / p_std_n * 100.0) if p_std_n else 0.0,
        paired_opf_rec_win_rate_pct=(p_opf_w / p_opf_n * 100.0) if p_opf_n else 0.0,
        paired_standard_fixture_win_pct=p_std_fx,
        paired_opf_fixture_win_pct=p_opf_fx,
    )
