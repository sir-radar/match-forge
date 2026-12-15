import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PerformancePage } from "@/components/performance-page";

const competition = {
  id: "competition-1", name: "Premier League", country: "England", continent: "Europe",
  division: 1, type: "LEAGUE", season: "2026",
  availability: {
    fixtures: true, results: true, standings: true, h2h: true,
    forecast: true, xg: false, team_stats: true,
  },
  availability_status: "AVAILABLE", sources: {},
};

const performance = {
  analytics_policy_version: "pre-match-revisions-v2", analytics_horizon: "LATEST", competition_id: competition.id, league: competition.name, country: competition.country,
  continent: competition.continent, rating: "GOOD", forecasts: 86, outcome_hit_rate: 0.53,
  brier: 0.58, log_loss: 0.94, baseline_brier: 0.63, baseline_log_loss: 1.02,
  exact_score_rate: 0.12, top_three_score_rate: 0.31, top_five_score_rate: 0.45,
  total_goals_hit_rate: 0.54, btts_hit_rate: 0.51, latest_fifty_brier: 0.56,
  latest_fifty_log_loss: 0.91, latest_fifty_baseline_brier: 0.62,
  latest_fifty_baseline_log_loss: 1.01,
};

describe("PerformancePage", () => {
  // These tests drive navigation explicitly. Leave the background refresh
  // timer under test control so a loaded CI worker cannot introduce a poll.
  beforeEach(() => vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] }));
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("loads performance and sends selected filters", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      return json(url.includes("/v1/competitions")
        ? { competitions: [competition] }
        : performancePage([performance]));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<PerformancePage />);

    expect(await screen.findByRole("rowheader", { name: /Premier League/ })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Continent"), { target: { value: "Europe" } });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("continent=Europe"), expect.any(Object),
    ));
    fireEvent.change(screen.getByLabelText("Forecast horizon"), { target: { value: "24H" } });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("horizon=24H"), expect.any(Object)));
    fireEvent.change(screen.getByLabelText("Rating"), { target: { value: "GOOD" } });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/continent=Europe.*rating=GOOD/), expect.any(Object),
    ));
  });

  it("keeps ready leagues visible while another report is pending or failed", async () => {
    const pending = { ...performance, competition_id: "pending", league: "Pending league", report_status: "PENDING", rating: "UNRATED", forecasts: 10, brier: null, log_loss: null };
    const failed = { ...pending, competition_id: "failed", league: "Failed league", report_status: "FAILED" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => json(
      String(input).includes("/v1/competitions") ? { competitions: [competition] } : performancePage([performance, pending, failed]),
    )));
    render(<PerformancePage />);
    expect(await screen.findByRole("rowheader", { name: /Premier League/ })).toBeInTheDocument();
    expect(screen.getByText("Report pending")).toBeInTheDocument();
    expect(screen.getByText("Report failed; retry scheduled")).toBeInTheDocument();
    expect(screen.getAllByText("0.580").length).toBeGreaterThanOrEqual(1);
  });

  it("shows the empty state", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => json(
      String(input).includes("/v1/competitions") ? { competitions: [] } : performancePage([]),
    )));
    render(<PerformancePage />);

    expect(await screen.findByText("No leagues match these filters")).toBeInTheDocument();
  });

  it("requests and renders backend-driven pages", async () => {
    const items = Array.from({ length: 45 }, (_, index) => ({
      ...performance,
      analytics_policy_version: "pre-match-revisions-v2", analytics_horizon: "LATEST", competition_id: `competition-${index + 1}`,
      league: `League ${index + 1}`,
    }));
    const requestedUrls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return json({ competitions: [competition] });
      requestedUrls.push(url);
      const query = new URL(url).searchParams;
      const page = Number(query.get("page"));
      const pageSize = Number(query.get("page_size"));
      const start = (page - 1) * pageSize;
      return json(performancePage(items.slice(start, start + pageSize), page, pageSize, items.length));
    }));
    render(<PerformancePage />);

    expect(await screen.findByRole("rowheader", { name: /League 1$/ })).toBeInTheDocument();
    expect(screen.getAllByRole("rowheader")).toHaveLength(20);
    expect(screen.getByText("Showing 1–20 of 45 · Page 1 of 3")).toBeInTheDocument();
    expect(requestedUrls[0]).toContain("page=1&page_size=20");

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("rowheader", { name: /League 21$/ })).toBeInTheDocument();
    expect(screen.getByText("Showing 21–40 of 45 · Page 2 of 3")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("rowheader", { name: /League 41$/ })).toBeInTheDocument();
    expect(screen.getAllByRole("rowheader")).toHaveLength(5);
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Rows per page"), { target: { value: "50" } });
    await waitFor(() => expect(screen.getAllByRole("rowheader")).toHaveLength(45));
    expect(screen.getByText("Showing 1–45 of 45 · Page 1 of 1")).toBeInTheDocument();
    expect(requestedUrls.at(-1)).toContain("page=1&page_size=50");
  });

  it("returns to page one when filters change", async () => {
    const items = Array.from({ length: 25 }, (_, index) => ({
      ...performance, analytics_policy_version: "pre-match-revisions-v2", analytics_horizon: "LATEST", competition_id: `competition-${index + 1}`, league: `League ${index + 1}`,
    }));
    const requestedUrls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return json({ competitions: [competition] });
      requestedUrls.push(url);
      const query = new URL(url).searchParams;
      const page = Number(query.get("page"));
      const pageSize = Number(query.get("page_size"));
      const start = (page - 1) * pageSize;
      return json(performancePage(items.slice(start, start + pageSize), page, pageSize, items.length));
    }));
    render(<PerformancePage />);

    await screen.findByRole("rowheader", { name: /League 1$/ });
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByRole("rowheader", { name: /League 21$/ });
    fireEvent.change(screen.getByLabelText("Rating"), { target: { value: "GOOD" } });
    await waitFor(() => expect(requestedUrls.at(-1)).toMatch(/page=1.*page_size=20.*rating=GOOD/));
  });

  it("adopts a backend-clamped page after the result set shrinks", async () => {
    const items = Array.from({ length: 25 }, (_, index) => ({
      ...performance, analytics_policy_version: "pre-match-revisions-v2", analytics_horizon: "LATEST", competition_id: `competition-${index + 1}`, league: `League ${index + 1}`,
    }));
    const requestedPages: number[] = [];
    let shrunk = false;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return json({ competitions: [competition] });
      if (url.includes("/v1/performance/intelligence")) return new Response(null, { status: 404 });
      const requestedPage = Number(new URL(url).searchParams.get("page"));
      requestedPages.push(requestedPage);
      if (requestedPage === 2) shrunk = true;
      return json(shrunk
        ? performancePage(items.slice(0, 20), 1, 20, 20)
        : performancePage(items.slice(0, 20), 1, 20, 25));
    }));
    render(<PerformancePage />);

    await screen.findByText("Showing 1–20 of 25 · Page 1 of 2");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("Showing 1–20 of 20 · Page 1 of 1");
    await waitFor(() => expect(requestedPages).toEqual([1, 2, 1]));
  });

  it("renders League Intelligence overview, switches Top 10 perspectives, and opens league detail", async () => {
    const intelPayload = {
      analytics_policy_version: "pre-match-revisions-v2",
      analytics_horizon: "LATEST",
      summary: {
        total_leagues: 2,
        rated_leagues: 1,
        unrated_leagues: 1,
        total_settled_predictions: 108,
        overall_hit_rate: 0.54,
        overall_brier: 0.57,
        overall_baseline_brier: 0.63,
        overall_brier_skill: 0.095,
        overall_total_goals_rate: 0.55,
        overall_btts_rate: 0.52,
        best_performing_league: {
          competition_id: competition.id,
          league: "Premier League",
          country: "England",
          metric_label: "Brier skill",
          metric_value: 0.095,
          sample_size: 86,
        },
        strongest_market: { market_key: "TOTAL_GOALS_2_5", label: "Over / Under 2.5 Goals", hit_rate: 0.55, sample_size: 86 },
        improving_leagues: 1,
        declining_leagues: 0,
        attention_leagues: 0,
        stale_leagues: 0,
      },
      rankings: {
        prediction_performance: [
          {
            rank: 1,
            competition_id: competition.id,
            ranking_reason: "STRONG · +9.5% Brier skill vs baseline across 86 settled forecasts",
            league: intelligenceRow(competition.id, "Premier League", "England", 86, "GOOD"),
          },
        ],
        entertainment: [
          {
            rank: 1,
            competition_id: "comp-ent",
            ranking_reason: "3.45 goals/match · 68.0% Over 2.5 · 60.0% BTTS across 40 verified matches",
            league: {
              ...intelligenceRow("comp-ent", "Eredivisie", "Netherlands", 22, "UNRATED"),
              entertainment: {
                verified_matches: 40,
                avg_goals: 3.45,
                over_1_5_rate: 0.85,
                over_2_5_rate: 0.68,
                over_3_5_rate: 0.42,
                btts_rate: 0.60,
                draw_rate: 0.22,
                home_win_rate: 0.48,
                away_win_rate: 0.30,
                high_scoring_rate: 0.42,
                goalless_rate: 0.04,
              },
            },
          },
        ],
        data_coverage: [
          {
            rank: 1,
            competition_id: competition.id,
            ranking_reason: "98% settled forecast coverage (86/88 verified matches) · 100% capabilities · fresh",
            league: intelligenceRow(competition.id, "Premier League", "England", 86, "GOOD"),
          },
        ],
      },
      methodology: {
        prediction_min_sample: 50,
        entertainment_min_sample: 20,
        coverage_min_fixtures: 10,
        note: "Prediction performance, entertainment, and data coverage are ranked separately.",
      },
      market_summary: [
        { market_key: "RESULT_1X2", label: "1X2 Full-Time Result", category: "Outcome", hit_rate: 0.54, mean_probability: null, brier: null, sample_size: 86, leagues_covered: 1 },
      ],
      insights: [
        {
          id: "leader",
          severity: "positive",
          category: "Prediction Leadership",
          title: "Premier League (England) leads prediction skill",
          detail: "Achieves +9.5% Brier skill over baseline across 86 settled forecasts.",
          metric_explanation: "Brier Skill = 1 - (Model Brier / Baseline Brier).",
          competition_id: competition.id,
        },
      ],
      leagues: [
        intelligenceRow(competition.id, "Premier League", "England", 86, "GOOD"),
        intelligenceRow("comp-ent", "Eredivisie", "Netherlands", 22, "UNRATED"),
      ],
      unavailable_metrics: [
        { key: "betting_roi_yield", label: "ROI, Yield & Betting Profitability", reason: "No bookmaker odds stored." },
        { key: "half_time_goal_splits", label: "First-Half / Second-Half Goal Splits", reason: "Full-time scores only." },
      ],
    };

    const detailPayload = {
      analytics_policy_version: "pre-match-revisions-v2",
      analytics_horizon: "LATEST",
      league: intelligenceRow(competition.id, "Premier League", "England", 86, "GOOD"),
      matchforge_average: intelPayload.summary,
      market_summary: intelPayload.market_summary,
      market_reliability: null,
      monthly_series: [
        { period: "2026-10", forecasts: 40, outcome_hit_rate: 0.52, brier: 0.59, baseline_brier: 0.63, brier_skill: 0.063, log_loss: 0.95, total_goals_hit_rate: 0.55, btts_hit_rate: 0.50 },
        { period: "2026-11", forecasts: 46, outcome_hit_rate: 0.56, brier: 0.56, baseline_brier: 0.63, brier_skill: 0.111, log_loss: 0.91, total_goals_hit_rate: 0.57, btts_hit_rate: 0.54 },
      ],
      distribution: { periods: 2, min_hit_rate: 0.52, median_hit_rate: 0.54, max_hit_rate: 0.56, min_brier: 0.56, median_brier: 0.575, max_brier: 0.59, std_brier: 0.015, min_brier_skill: 0.063, median_brier_skill: 0.087, max_brier_skill: 0.111 },
      season_breakdown: [{ season: "2026/27", forecasts: 86, outcome_hit_rate: 0.53, brier: 0.58, baseline_brier: 0.63, brier_skill: 0.079, log_loss: 0.94, total_goals_hit_rate: 0.54, btts_hit_rate: 0.51, avg_goals: 2.85, over_2_5_rate: 0.56, btts_rate: 0.52 }],
      insights: intelPayload.insights,
      unavailable_metrics: intelPayload.unavailable_metrics,
    };

    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions?") || url.includes("/v1/competitions&")) return json({ competitions: [competition] });
      if (url.includes("/v1/performance/intelligence")) return json(intelPayload);
      if (url.includes(`/v1/competitions/${competition.id}/intelligence`)) return json(detailPayload);
      return json(performancePage([performance]));
    }));

    render(<PerformancePage />);

    expect(await screen.findByText("Top 10 League Intelligence")).toBeInTheDocument();
    expect(screen.getByText("ROI, Yield & Betting Profitability")).toBeInTheDocument();

    // Switch to Entertainment ranking perspective
    fireEvent.click(screen.getByRole("tab", { name: "Most entertaining leagues" }));
    expect(await screen.findByText(/3.45 goals\/match/)).toBeInTheDocument();

    // Switch back to Prediction performance and inspect Premier League
    fireEvent.click(screen.getByRole("tab", { name: "Best prediction performance" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Inspect →" })[0]);
    expect(await screen.findByText("Individual League Analysis")).toBeInTheDocument();
    expect(await screen.findByText("Season-by-Season Performance")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close detail" }));
    await waitFor(() => expect(screen.queryByText("Individual League Analysis")).not.toBeInTheDocument());
  });
});

function intelligenceRow(id: string, league: string, country: string, forecasts: number, rating: "UNRATED" | "WATCH" | "GOOD" | "STRONG") {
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
    sample_confidence: forecasts >= 100 ? "MODERATE" : forecasts >= 50 ? "LIMITED" : "INSUFFICIENT",
    forecasts,
    outcome_hit_rate: 0.53,
    brier: 0.58,
    log_loss: 0.94,
    baseline_brier: 0.63,
    baseline_log_loss: 1.02,
    brier_skill: 0.079,
    log_loss_skill: 0.08,
    exact_score_rate: 0.12,
    top_three_score_rate: 0.31,
    top_five_score_rate: 0.45,
    total_goals_hit_rate: 0.54,
    btts_hit_rate: 0.51,
    latest_fifty_brier: 0.56,
    latest_fifty_log_loss: 0.91,
    trend: { direction: forecasts >= 50 ? "IMPROVING" : "INSUFFICIENT_DATA", brier_delta: forecasts >= 50 ? -0.02 : null, recent_forecasts: Math.min(50, forecasts) },
    entertainment: { verified_matches: 88, avg_goals: 2.85, over_1_5_rate: 0.78, over_2_5_rate: 0.56, over_3_5_rate: 0.30, btts_rate: 0.52, draw_rate: 0.24, home_win_rate: 0.46, away_win_rate: 0.30, high_scoring_rate: 0.30, goalless_rate: 0.07 },
    coverage: { total_fixtures: 100, finished_verified: 88, scheduled_fixtures: 12, postponed_fixtures: 0, cancelled_fixtures: 0, abandoned_fixtures: 0, unresolved_fixtures: 12, settled_forecast_coverage: 0.98, capability_score: 1.0, coverage_score: 0.99, availability_status: "FORECAST_AVAILABLE", forecast_available: true, results_available: true, fixtures_available: true, standings_available: true, h2h_available: true, xg_available: false, team_stats_available: true, updated_at: "2026-12-15T10:00:00Z", latest_kickoff_at: "2026-12-14T20:00:00Z", freshness_days: 0, is_stale: false },
    prediction_rank: forecasts >= 50 ? 1 : null,
    entertainment_rank: 1,
    coverage_rank: 1,
  };
}

function performancePage(items: Record<string, unknown>[], page = 1, pageSize = 20, totalItems = items.length) {
  return {
    performance: items,
    pagination: { page, page_size: pageSize, total_items: totalItems, total_pages: totalItems === 0 ? 0 : Math.ceil(totalItems / pageSize) },
  };
}

function json(value: object) {
  return new Response(JSON.stringify(value), { status: 200, headers: { "Content-Type": "application/json" } });
}
