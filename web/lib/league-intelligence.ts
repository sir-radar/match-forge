import type {
  Competition,
  ExecutiveSummary,
  GroundedInsight,
  LeagueIntelligence,
  LeagueIntelligenceRow,
  MarketSummaryRow,
  Performance,
  PerformanceTrend,
  RankingEntry,
} from "@/lib/contracts";

export type RankingPerspective = "prediction" | "entertainment" | "coverage";

export type QuickFilter =
  | "all"
  | "best_prediction"
  | "improving"
  | "declining"
  | "most_entertaining"
  | "best_coverage"
  | "attention";

export type ExplorerSort =
  | "default"
  | "composite_score"
  | "hp_rate"
  | "brier_skill"
  | "hit_rate"
  | "forecasts"
  | "avg_goals"
  | "coverage";

export function formatPercent(value: number | null, decimals = 1): string {
  if (value === null || !Number.isFinite(value)) return "—";
  return `${(value * 100).toFixed(decimals)}%`;
}

export function formatPercentWithSample(value: number | null, sampleSize: number, decimals = 1): string {
  if (value === null || !Number.isFinite(value) || sampleSize <= 0) return "—";
  return `${(value * 100).toFixed(decimals)}% (n=${sampleSize})`;
}

export function formatBrier(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "—";
  return value.toFixed(3);
}

export function formatSkill(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "—";
  const pct = value * 100;
  return `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

export function formatFreshness(days: number | null): string {
  if (days === null || !Number.isFinite(days)) return "Unknown";
  if (days <= 0) return "Today";
  if (days === 1) return "1d ago";
  return `${days}d ago`;
}

export function trendBadgeText(trend: PerformanceTrend): string {
  switch (trend.direction) {
    case "IMPROVING":
      return trend.brier_delta !== null ? `Improving (${trend.brier_delta.toFixed(3)})` : "Improving";
    case "DECLINING":
      return trend.brier_delta !== null ? `Declining (+${trend.brier_delta.toFixed(3)})` : "Declining";
    case "STABLE":
      return "Stable";
    default:
      return "Insufficient sample";
  }
}

export function confidenceBadgeLabel(confidence: LeagueIntelligenceRow["sample_confidence"]): string {
  switch (confidence) {
    case "HIGH":
      return "High confidence (200+)";
    case "MODERATE":
      return "Moderate sample (100–199)";
    case "LIMITED":
      return "Limited sample (50–99)";
    default:
      return "Unrated (<50)";
  }
}

export function compositeStatusLabel(status: "QUALIFIED" | "PROVISIONAL" | "INSUFFICIENT" | undefined): string {
  switch (status) {
    case "QUALIFIED":
      return "Qualified";
    case "PROVISIONAL":
      return "Provisional";
    default:
      return "Insufficient";
  }
}

export function compositeConfidenceLabel(
  confidence: "HIGH" | "MODERATE" | "LIMITED" | "PROVISIONAL" | "INSUFFICIENT" | undefined,
): string {
  switch (confidence) {
    case "HIGH":
      return "High (≥100 both)";
    case "MODERATE":
      return "Moderate (≥50 both)";
    case "LIMITED":
      return "Limited (≥20 both)";
    case "PROVISIONAL":
      return "Provisional (<20)";
    default:
      return "Insufficient";
  }
}

export function computeBrierSkill(brier: number | null, baselineBrier: number | null): number | null {
  if (brier === null || baselineBrier === null || baselineBrier <= 0) return null;
  return 1 - brier / baselineBrier;
}

export function filterIntelligenceLeagues(
  rows: LeagueIntelligenceRow[],
  options: { search: string; quickFilter: QuickFilter; continent: string; country: string; competition?: string; rating: string; minForecasts: number },
): LeagueIntelligenceRow[] {
  const q = options.search.trim().toLowerCase();
  return rows.filter((row) => {
    if (options.continent && row.continent !== options.continent) return false;
    if (options.country && row.country !== options.country) return false;
    if (options.competition && row.competition_id !== options.competition) return false;
    if (options.rating && row.rating !== options.rating) return false;
    if (row.forecasts < options.minForecasts) return false;
    if (q && !row.league.toLowerCase().includes(q) && !row.country.toLowerCase().includes(q)) return false;

    switch (options.quickFilter) {
      case "best_prediction":
        if (row.composite) {
          return row.composite.status === "QUALIFIED";
        }
        return row.forecasts >= 50 && (row.rating === "STRONG" || row.rating === "GOOD");
      case "improving":
        return row.trend.direction === "IMPROVING";
      case "declining":
        return row.trend.direction === "DECLINING";
      case "most_entertaining":
        return row.entertainment.verified_matches >= 20 && (row.entertainment.avg_goals ?? 0) >= 2.5;
      case "best_coverage":
        return row.coverage.total_fixtures >= 10 && row.coverage.coverage_score >= 0.6;
      case "attention":
        return row.rating === "WATCH" || row.report_status === "FAILED" || row.coverage.is_stale || row.trend.direction === "DECLINING";
      default:
        return true;
    }
  });
}

export function sortIntelligenceLeagues(rows: LeagueIntelligenceRow[], sortBy: ExplorerSort): LeagueIntelligenceRow[] {
  if (sortBy === "default") return rows;
  const copy = [...rows];
  copy.sort((a, b) => {
    switch (sortBy) {
      case "composite_score":
        return (
          (b.composite?.composite_score ?? -Infinity) - (a.composite?.composite_score ?? -Infinity) ||
          (b.composite?.hp_adjusted_rate ?? -Infinity) - (a.composite?.hp_adjusted_rate ?? -Infinity) ||
          b.forecasts - a.forecasts
        );
      case "hp_rate":
        return (
          (b.composite?.hp_adjusted_rate ?? -Infinity) - (a.composite?.hp_adjusted_rate ?? -Infinity) ||
          (b.composite?.hp_fixtures ?? 0) - (a.composite?.hp_fixtures ?? 0)
        );
      case "brier_skill":
        return (b.brier_skill ?? -Infinity) - (a.brier_skill ?? -Infinity) || b.forecasts - a.forecasts;
      case "hit_rate":
        return (b.outcome_hit_rate ?? -Infinity) - (a.outcome_hit_rate ?? -Infinity) || b.forecasts - a.forecasts;
      case "forecasts":
        return b.forecasts - a.forecasts;
      case "avg_goals":
        return (b.entertainment.avg_goals ?? -Infinity) - (a.entertainment.avg_goals ?? -Infinity);
      case "coverage":
        return b.coverage.coverage_score - a.coverage.coverage_score;
      default:
        return 0;
    }
  });
  return copy;
}

/**
 * Fallback derivation from `/v1/performance` + `/v1/competitions` when `/v1/performance/intelligence`
 * is unavailable (e.g., mocked legacy E2E routes). Never fabricates missing entertainment or ROI values.
 */
function computeSampleConfidence(forecasts: number): LeagueIntelligenceRow["sample_confidence"] {
  if (forecasts >= 200) return "HIGH";
  if (forecasts >= 100) return "MODERATE";
  if (forecasts >= 50) return "LIMITED";
  return "INSUFFICIENT";
}

function toLeagueIntelligenceRow(row: Performance, comp: Competition | undefined): LeagueIntelligenceRow {
  const brierSkill = computeBrierSkill(row.brier, row.baseline_brier);
  const logLossSkill = row.log_loss !== null && row.baseline_log_loss !== null ? row.baseline_log_loss - row.log_loss : null;
  const recent = Math.min(50, row.forecasts);
  let direction: PerformanceTrend["direction"] = "INSUFFICIENT_DATA";
  let brierDelta: number | null = null;
  if (row.forecasts >= 50 && row.brier !== null && row.latest_fifty_brier !== null) {
    brierDelta = row.latest_fifty_brier - row.brier;
    direction = brierDelta <= -0.01 ? "IMPROVING" : brierDelta >= 0.01 ? "DECLINING" : "STABLE";
  }
  const avail = comp?.availability;
  const capFlags = avail ? [avail.fixtures, avail.results, avail.standings, avail.h2h, avail.forecast, avail.team_stats] : [];
  const capScore = capFlags.length ? capFlags.filter(Boolean).length / capFlags.length : 0;
  const status = row.report_status ?? (row.forecasts > 0 ? "READY" : "EMPTY");
  return {
    competition_id: row.competition_id,
    league: row.league,
    country: row.country,
    continent: row.continent,
    division: comp?.division ?? null,
    competition_type: comp?.type ?? "LEAGUE",
    season_label: comp?.season ?? "Current",
    report_status: status,
    rating: row.rating,
    sample_confidence: computeSampleConfidence(row.forecasts),
    forecasts: row.forecasts,
    outcome_hit_rate: row.outcome_hit_rate,
    brier: row.brier,
    log_loss: row.log_loss,
    baseline_brier: row.baseline_brier,
    baseline_log_loss: row.baseline_log_loss,
    brier_skill: brierSkill,
    log_loss_skill: logLossSkill,
    exact_score_rate: row.exact_score_rate,
    top_three_score_rate: row.top_three_score_rate,
    top_five_score_rate: row.top_five_score_rate,
    total_goals_hit_rate: row.total_goals_hit_rate,
    btts_hit_rate: row.btts_hit_rate,
    latest_fifty_brier: row.latest_fifty_brier,
    latest_fifty_log_loss: row.latest_fifty_log_loss,
    trend: { direction, brier_delta: brierDelta, recent_forecasts: recent },
    entertainment: {
      verified_matches: 0, avg_goals: null, over_1_5_rate: null, over_2_5_rate: null, over_3_5_rate: null,
      btts_rate: null, draw_rate: null, home_win_rate: null, away_win_rate: null, high_scoring_rate: null, goalless_rate: null,
    },
    coverage: {
      total_fixtures: row.forecasts, finished_verified: row.forecasts, scheduled_fixtures: 0, postponed_fixtures: 0,
      cancelled_fixtures: 0, abandoned_fixtures: 0, unresolved_fixtures: 0,
      settled_forecast_coverage: row.forecasts > 0 ? 1 : null,
      capability_score: capScore,
      coverage_score: (status === "READY" ? 0.6 : 0.2) + 0.4 * capScore,
      availability_status: comp?.availability_status ?? "UNKNOWN",
      forecast_available: avail?.forecast ?? false, results_available: avail?.results ?? false,
      fixtures_available: avail?.fixtures ?? false, standings_available: avail?.standings ?? false,
      h2h_available: avail?.h2h ?? false, xg_available: avail?.xg ?? false, team_stats_available: avail?.team_stats ?? false,
      updated_at: new Date().toISOString(), latest_kickoff_at: null, freshness_days: null, is_stale: false,
    },
    prediction_rank: null, entertainment_rank: null, coverage_rank: null,
  };
}

function aggregateLeagueStats(leagues: LeagueIntelligenceRow[]) {
  let totalForecasts = 0, hitSum = 0, hitWeight = 0, brierSum = 0, baseSum = 0, brierWeight = 0;
  let rated = 0, improving = 0, declining = 0, attention = 0;
  for (const l of leagues) {
    totalForecasts += l.forecasts;
    if (l.rating !== "UNRATED") rated++;
    if (l.trend.direction === "IMPROVING") improving++;
    if (l.trend.direction === "DECLINING") declining++;
    if (l.rating === "WATCH" || l.report_status === "FAILED") attention++;
    if (l.forecasts <= 0 || l.report_status !== "READY") continue;
    if (l.outcome_hit_rate !== null) { hitSum += l.outcome_hit_rate * l.forecasts; hitWeight += l.forecasts; }
    if (l.brier !== null && l.baseline_brier !== null) {
      brierSum += l.brier * l.forecasts; baseSum += l.baseline_brier * l.forecasts; brierWeight += l.forecasts;
    }
  }
  const overallHit = hitWeight > 0 ? hitSum / hitWeight : null;
  const overallBrier = brierWeight > 0 ? brierSum / brierWeight : null;
  const overallBase = brierWeight > 0 ? baseSum / brierWeight : null;
  return {
    totalForecasts, rated, improving, declining, attention,
    overallHit, overallBrier, overallBase, overallSkill: computeBrierSkill(overallBrier, overallBase),
  };
}

export function deriveIntelligenceFromPerformance(
  rows: Performance[],
  competitions: Competition[],
  horizon = "LATEST",
): LeagueIntelligence {
  const compMap = new Map(competitions.map((c) => [c.id, c]));
  const leagues = rows.map((row) => toLeagueIntelligenceRow(row, compMap.get(row.competition_id)));

  const eligiblePred = leagues
    .filter((l) => l.forecasts >= 50 && l.report_status === "READY" && l.brier_skill !== null)
    .sort((a, b) => (b.brier_skill ?? 0) - (a.brier_skill ?? 0) || b.forecasts - a.forecasts)
    .slice(0, 10);

  const predictionRankings: RankingEntry[] = eligiblePred.map((l, idx) => {
    l.prediction_rank = idx + 1;
    return {
      rank: idx + 1,
      competition_id: l.competition_id,
      ranking_reason: `${l.rating} · ${formatSkill(l.brier_skill)} Brier skill vs baseline across ${l.forecasts} settled forecasts (${formatPercent(l.outcome_hit_rate)} 1X2 hit rate)`,
      league: l,
    };
  });

  const {
    totalForecasts,
    rated,
    improving,
    declining,
    attention,
    overallHit,
    overallBrier,
    overallBase,
    overallSkill,
  } = aggregateLeagueStats(leagues);

  const marketSummary: MarketSummaryRow[] = [
    weightedMarket("RESULT_1X2", "1X2 Full-Time Result", "Outcome", leagues, (l) => l.outcome_hit_rate),
    weightedMarket("TOTAL_GOALS_2_5", "Over / Under 2.5 Goals", "Goals", leagues, (l) => l.total_goals_hit_rate),
    weightedMarket("BTTS", "Both Teams to Score", "Goals", leagues, (l) => l.btts_hit_rate),
    weightedMarket("TOP_3_SCORE", "Top-3 Score Categories", "Exact Score", leagues, (l) => l.top_three_score_rate),
    weightedMarket("TOP_5_SCORE", "Top-5 Score Categories", "Exact Score", leagues, (l) => l.top_five_score_rate),
    weightedMarket("EXACT_SCORE", "Exact Scoreline", "Exact Score", leagues, (l) => l.exact_score_rate),
  ];

  const strongest = marketSummary.filter((m) => m.sample_size >= 50 && m.hit_rate !== null).sort((a, b) => (b.hit_rate ?? 0) - (a.hit_rate ?? 0))[0] ?? null;

  const summary: ExecutiveSummary = {
    total_leagues: leagues.length,
    rated_leagues: rated,
    unrated_leagues: leagues.length - rated,
    total_settled_predictions: totalForecasts,
    overall_hit_rate: overallHit,
    overall_brier: overallBrier,
    overall_baseline_brier: overallBase,
    overall_brier_skill: overallSkill,
    overall_total_goals_rate: marketSummary[1]?.hit_rate ?? null,
    overall_btts_rate: marketSummary[2]?.hit_rate ?? null,
    best_performing_league: eligiblePred[0]
      ? {
          competition_id: eligiblePred[0].competition_id,
          league: eligiblePred[0].league,
          country: eligiblePred[0].country,
          metric_label: "Brier skill",
          metric_value: eligiblePred[0].brier_skill,
          sample_size: eligiblePred[0].forecasts,
        }
      : null,
    strongest_market: strongest
      ? { market_key: strongest.market_key, label: strongest.label, hit_rate: strongest.hit_rate, sample_size: strongest.sample_size }
      : null,
    improving_leagues: improving,
    declining_leagues: declining,
    attention_leagues: attention,
    stale_leagues: 0,
  };

  const insights: GroundedInsight[] = [];
  if (summary.best_performing_league && summary.best_performing_league.metric_value !== null) {
    insights.push({
      id: "fallback-leader",
      severity: "positive",
      category: "Prediction Leadership",
      title: `${summary.best_performing_league.league} leads settled prediction skill`,
      detail: `${formatSkill(summary.best_performing_league.metric_value)} Brier skill across ${summary.best_performing_league.sample_size} settled forecasts.`,
      metric_explanation: "Brier Skill = 1 - (Model Brier / Baseline Brier).",
      competition_id: summary.best_performing_league.competition_id,
    });
  }

  return {
    analytics_policy_version: "pre-match-revisions-v2",
    analytics_horizon: horizon,
    summary,
    rankings: {
      prediction_performance: predictionRankings,
      entertainment: [],
      data_coverage: [],
    },
    methodology: {
      prediction_min_sample: 50,
      entertainment_min_sample: 20,
      coverage_min_fixtures: 10,
      note: "Prediction performance, entertainment, and data coverage are ranked separately and never blended into one score.",
    },
    market_summary: marketSummary,
    insights,
    leagues,
    unavailable_metrics: [
      { key: "betting_roi_yield", label: "ROI & Yield", reason: "MatchForge stores no bookmaker odds or stake records." },
      { key: "half_time_goal_splits", label: "1H / 2H Goal Splits", reason: "Historical fixtures store full-time regulation-90 scores only." },
    ],
  };
}

function weightedMarket(
  key: string,
  label: string,
  category: string,
  leagues: LeagueIntelligenceRow[],
  pick: (l: LeagueIntelligenceRow) => number | null,
): MarketSummaryRow {
  let sum = 0;
  let weight = 0;
  let count = 0;
  for (const l of leagues) {
    if (l.forecasts <= 0 || l.report_status !== "READY") continue;
    const v = pick(l);
    if (v !== null) {
      sum += v * l.forecasts;
      weight += l.forecasts;
      count++;
    }
  }
  return {
    market_key: key,
    label,
    category,
    hit_rate: weight > 0 ? sum / weight : null,
    mean_probability: null,
    brier: null,
    sample_size: weight,
    leagues_covered: count,
  };
}
