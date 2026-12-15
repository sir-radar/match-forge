import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const ARTIFACT_DIR = "/Users/radar/.gemini/antigravity/brain/0e605919-9335-4f0d-915e-676b60c9b84f";

const competitions = [
  {
    id: "31ba91ba-d228-41f7-b5fd-dd9222aa95dc",
    name: "Premier League",
    country: "England",
    continent: "Europe",
    division: 1,
    type: "LEAGUE",
    season: "2026/27",
    availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: true },
    availability_status: "FORECAST_AVAILABLE",
    sources: { fixtures: ["api_football"] },
  },
  {
    id: "41ba91ba-d228-41f7-b5fd-dd9222aa95dd",
    name: "Eredivisie",
    country: "Netherlands",
    continent: "Europe",
    division: 1,
    type: "LEAGUE",
    season: "2026/27",
    availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: true },
    availability_status: "FORECAST_AVAILABLE",
    sources: { fixtures: ["api_football"] },
  },
  {
    id: "51ba91ba-d228-41f7-b5fd-dd9222aa95de",
    name: "Bundesliga",
    country: "Germany",
    continent: "Europe",
    division: 1,
    type: "LEAGUE",
    season: "2026/27",
    availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: true },
    availability_status: "FORECAST_AVAILABLE",
    sources: { fixtures: ["api_football"] },
  },
];

function makeRow(
  id: string,
  league: string,
  country: string,
  forecasts: number,
  rating: "UNRATED" | "WATCH" | "GOOD" | "STRONG",
  hitRate: number,
  brier: number,
  avgGoals: number,
  over25: number,
  btts: number,
  predRank: number | null,
  entRank: number | null,
  covRank: number | null,
) {
  return {
    competition_id: id,
    league,
    country,
    continent: "Europe",
    division: 1,
    competition_type: "LEAGUE",
    season_label: "2026/27",
    report_status: "READY",
    rating,
    sample_confidence: forecasts >= 200 ? "HIGH" : forecasts >= 100 ? "MODERATE" : forecasts >= 50 ? "LIMITED" : "INSUFFICIENT",
    forecasts,
    outcome_hit_rate: hitRate,
    brier,
    log_loss: 0.91,
    baseline_brier: 0.63,
    baseline_log_loss: 1.02,
    brier_skill: 1 - brier / 0.63,
    log_loss_skill: 0.11,
    exact_score_rate: 0.12,
    top_three_score_rate: 0.33,
    top_five_score_rate: 0.48,
    total_goals_hit_rate: 0.57,
    btts_hit_rate: 0.55,
    latest_fifty_brier: brier - 0.02,
    latest_fifty_log_loss: 0.88,
    trend: { direction: forecasts >= 50 ? "IMPROVING" : "INSUFFICIENT_DATA", brier_delta: forecasts >= 50 ? -0.02 : null, recent_forecasts: Math.min(50, forecasts) },
    entertainment: {
      verified_matches: 140,
      avg_goals: avgGoals,
      over_1_5_rate: 0.82,
      over_2_5_rate: over25,
      over_3_5_rate: 0.36,
      btts_rate: btts,
      draw_rate: 0.23,
      home_win_rate: 0.47,
      away_win_rate: 0.30,
      high_scoring_rate: 0.36,
      goalless_rate: 0.05,
    },
    coverage: {
      total_fixtures: 150,
      finished_verified: 140,
      scheduled_fixtures: 10,
      postponed_fixtures: 0,
      cancelled_fixtures: 0,
      abandoned_fixtures: 0,
      unresolved_fixtures: 10,
      settled_forecast_coverage: forecasts / 140,
      capability_score: 1.0,
      coverage_score: 0.96,
      availability_status: "FORECAST_AVAILABLE",
      forecast_available: true,
      results_available: true,
      fixtures_available: true,
      standings_available: true,
      h2h_available: true,
      xg_available: false,
      team_stats_available: true,
      updated_at: "2026-12-15T10:00:00Z",
      latest_kickoff_at: "2026-12-14T20:00:00Z",
      freshness_days: 0,
      is_stale: false,
    },
    prediction_rank: predRank,
    entertainment_rank: entRank,
    coverage_rank: covRank,
  };
}

const rows = [
  makeRow(competitions[0].id, "Premier League", "England", 136, "STRONG", 0.562, 0.538, 2.91, 0.58, 0.55, 1, 3, 1),
  makeRow(competitions[2].id, "Bundesliga", "Germany", 128, "GOOD", 0.541, 0.558, 3.24, 0.64, 0.61, 2, 2, 2),
  makeRow(competitions[1].id, "Eredivisie", "Netherlands", 24, "UNRATED", 0.625, 0.490, 3.48, 0.69, 0.63, null, 1, 3),
];

const intelligencePayload = {
  analytics_policy_version: "pre-match-revisions-v2",
  analytics_horizon: "LATEST",
  checkpoint: "v1;reports=1",
  summary: {
    total_leagues: 3,
    rated_leagues: 2,
    unrated_leagues: 1,
    total_settled_predictions: 288,
    overall_hit_rate: 0.556,
    overall_brier: 0.543,
    overall_baseline_brier: 0.630,
    overall_brier_skill: 0.138,
    overall_total_goals_rate: 0.57,
    overall_btts_rate: 0.55,
    best_performing_league: {
      competition_id: competitions[0].id,
      league: "Premier League",
      country: "England",
      metric_label: "Brier skill",
      metric_value: 1 - 0.538 / 0.63,
      sample_size: 136,
    },
    strongest_market: { market_key: "TOTAL_GOALS_2_5", label: "Over / Under 2.5 Goals", hit_rate: 0.57, sample_size: 288 },
    improving_leagues: 2,
    declining_leagues: 0,
    attention_leagues: 0,
    stale_leagues: 0,
  },
  rankings: {
    prediction_performance: [
      { rank: 1, competition_id: rows[0].competition_id, ranking_reason: "STRONG · +14.6% Brier skill vs baseline across 136 settled forecasts (56.2% 1X2 hit rate)", league: rows[0] },
      { rank: 2, competition_id: rows[1].competition_id, ranking_reason: "GOOD · +11.4% Brier skill vs baseline across 128 settled forecasts (54.1% 1X2 hit rate)", league: rows[1] },
    ],
    entertainment: [
      { rank: 1, competition_id: rows[2].competition_id, ranking_reason: "3.48 goals/match · 69.0% Over 2.5 · 63.0% BTTS across 140 verified matches", league: rows[2] },
      { rank: 2, competition_id: rows[1].competition_id, ranking_reason: "3.24 goals/match · 64.0% Over 2.5 · 61.0% BTTS across 140 verified matches", league: rows[1] },
      { rank: 3, competition_id: rows[0].competition_id, ranking_reason: "2.91 goals/match · 58.0% Over 2.5 · 55.0% BTTS across 140 verified matches", league: rows[0] },
    ],
    data_coverage: [
      { rank: 1, competition_id: rows[0].competition_id, ranking_reason: "97% settled forecast coverage (136/140 verified matches) · 100% capabilities · fresh", league: rows[0] },
      { rank: 2, competition_id: rows[1].competition_id, ranking_reason: "91% settled forecast coverage (128/140 verified matches) · 100% capabilities · fresh", league: rows[1] },
      { rank: 3, competition_id: rows[2].competition_id, ranking_reason: "17% settled forecast coverage (24/140 verified matches) · 100% capabilities · fresh", league: rows[2] },
    ],
  },
  methodology: {
    prediction_min_sample: 50,
    entertainment_min_sample: 20,
    coverage_min_fixtures: 10,
    note: "Prediction performance, entertainment, and data coverage are ranked separately and never blended into one score.",
  },
  market_summary: [
    { market_key: "RESULT_1X2", label: "1X2 Full-Time Result", category: "Outcome", hit_rate: 0.556, mean_probability: null, brier: null, sample_size: 288, leagues_covered: 3 },
    { market_key: "TOTAL_GOALS_2_5", label: "Over / Under 2.5 Goals", category: "Goals", hit_rate: 0.57, mean_probability: null, brier: null, sample_size: 288, leagues_covered: 3 },
    { market_key: "BTTS", label: "Both Teams to Score", category: "Goals", hit_rate: 0.55, mean_probability: null, brier: null, sample_size: 288, leagues_covered: 3 },
  ],
  insights: [
    {
      id: "top-league-leader",
      severity: "positive",
      category: "Prediction Leadership",
      title: "Premier League (England) leads prediction skill",
      detail: "Achieves +14.6% Brier skill over baseline across 136 settled forecasts.",
      metric_explanation: "Brier Skill = 1 - (Model Brier / Baseline Brier).",
      competition_id: competitions[0].id,
    },
    {
      id: "small-sample-eredivisie",
      severity: "info",
      category: "Sample Confidence",
      title: "Eredivisie shows early promise but remains unrated",
      detail: "+22.2% Brier skill over 24 settled forecasts; requires 50+ forecasts before entering Top 10 rankings.",
      metric_explanation: "Minimum sample gate prevents small-sample variance from distorting leaderboards.",
      competition_id: competitions[1].id,
    },
  ],
  leagues: rows,
  unavailable_metrics: [
    { key: "betting_roi_yield", label: "ROI, Yield & Betting Profitability", reason: "MatchForge stores no bookmaker odds or stake records." },
    { key: "half_time_goal_splits", label: "First-Half / Second-Half Goal Splits", reason: "Canonical product_fixtures store regulation-90 scores only." },
  ],
};

const detailPayload = {
  analytics_policy_version: "pre-match-revisions-v2",
  analytics_horizon: "LATEST",
  league: rows[0],
  matchforge_average: intelligencePayload.summary,
  market_summary: intelligencePayload.market_summary,
  market_reliability: null,
  monthly_series: [
    { period: "2026-09", forecasts: 42, outcome_hit_rate: 0.52, brier: 0.57, baseline_brier: 0.63, brier_skill: 0.095, log_loss: 0.94, total_goals_hit_rate: 0.55, btts_hit_rate: 0.52 },
    { period: "2026-10", forecasts: 46, outcome_hit_rate: 0.56, brier: 0.54, baseline_brier: 0.63, brier_skill: 0.143, log_loss: 0.91, total_goals_hit_rate: 0.58, btts_hit_rate: 0.56 },
    { period: "2026-11", forecasts: 48, outcome_hit_rate: 0.58, brier: 0.51, baseline_brier: 0.63, brier_skill: 0.190, log_loss: 0.87, total_goals_hit_rate: 0.59, btts_hit_rate: 0.57 },
  ],
  distribution: { periods: 3, min_hit_rate: 0.52, median_hit_rate: 0.56, max_hit_rate: 0.58, min_brier: 0.51, median_brier: 0.54, max_brier: 0.57, std_brier: 0.024, min_brier_skill: 0.095, median_brier_skill: 0.143, max_brier_skill: 0.190 },
  season_breakdown: [
    { season: "2025/26", forecasts: 60, outcome_hit_rate: 0.53, brier: 0.56, baseline_brier: 0.63, brier_skill: 0.111, log_loss: 0.93, total_goals_hit_rate: 0.55, btts_hit_rate: 0.53, avg_goals: 2.81, over_2_5_rate: 0.54, btts_rate: 0.51 },
    { season: "2026/27", forecasts: 76, outcome_hit_rate: 0.58, brier: 0.52, baseline_brier: 0.63, brier_skill: 0.175, log_loss: 0.89, total_goals_hit_rate: 0.59, btts_hit_rate: 0.57, avg_goals: 2.98, over_2_5_rate: 0.60, btts_rate: 0.58 },
  ],
  insights: intelligencePayload.insights,
  unavailable_metrics: intelligencePayload.unavailable_metrics,
};

test.beforeEach(async ({ page }) => {
  await page.route("http://127.0.0.1:8080/**", async (route) => {
    const url = route.request().url();
    if (url.includes("/v1/competitions?")) {
      await route.fulfill({ json: { competitions } });
      return;
    }
    if (url.includes("/v1/performance/intelligence")) {
      await route.fulfill({ json: intelligencePayload });
      return;
    }
    if (url.includes(`/v1/competitions/${competitions[0].id}/intelligence`)) {
      await route.fulfill({ json: detailPayload });
      return;
    }
    if (url.includes("/v1/performance?")) {
      await route.fulfill({
        json: {
          checkpoint: "v1;reports=1",
          performance: rows.map((r) => ({
            analytics_policy_version: "pre-match-revisions-v2",
            analytics_horizon: "LATEST",
            competition_id: r.competition_id,
            league: r.league,
            country: r.country,
            continent: r.continent,
            rating: r.rating,
            forecasts: r.forecasts,
            outcome_hit_rate: r.outcome_hit_rate,
            brier: r.brier,
            log_loss: r.log_loss,
            baseline_brier: r.baseline_brier,
            baseline_log_loss: r.baseline_log_loss,
            exact_score_rate: r.exact_score_rate,
            top_three_score_rate: r.top_three_score_rate,
            top_five_score_rate: r.top_five_score_rate,
            total_goals_hit_rate: r.total_goals_hit_rate,
            btts_hit_rate: r.btts_hit_rate,
            latest_fifty_brier: r.latest_fifty_brier,
            latest_fifty_log_loss: r.latest_fifty_log_loss,
            latest_fifty_baseline_brier: 0.62,
            latest_fifty_baseline_log_loss: 1.00,
          })),
          pagination: { page: 1, page_size: 20, total_items: rows.length, total_pages: 1 },
        },
      });
      return;
    }
    await route.fulfill({ json: {} });
  });
});

test("League Intelligence Dashboard overview, detail view, and accessibility", async ({ page }) => {
  await page.goto("/performance");
  await expect(page.getByRole("heading", { name: "League-level performance" })).toBeVisible();
  await expect(page.getByText("Top 10 League Intelligence")).toBeVisible();
  await expect(page.getByText("ROI, Yield & Betting Profitability")).toBeVisible();

  if (test.info().project.name === "desktop") {
    await page.screenshot({ path: `${ARTIFACT_DIR}/performance-overview-desktop.png`, fullPage: true });
  } else {
    await page.screenshot({ path: `${ARTIFACT_DIR}/performance-overview-mobile.png`, fullPage: true });
  }

  // Switch perspectives
  await page.getByRole("tab", { name: "Most entertaining leagues" }).click();
  await expect(page.getByText(/3.48 goals\/match/)).toBeVisible();

  await page.getByRole("tab", { name: "Best prediction performance" }).click();
  await page.getByRole("button", { name: "Inspect →" }).first().click();
  await expect(page.getByText("Individual League Analysis")).toBeVisible();
  await expect(page.getByText("Season-by-Season Performance")).toBeVisible();

  if (test.info().project.name === "desktop") {
    await page.screenshot({ path: `${ARTIFACT_DIR}/performance-league-detail-desktop.png`, fullPage: true });
  }

  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
