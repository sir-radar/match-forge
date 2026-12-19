import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppShell } from "@/components/app-shell";
import { RecommendedPage } from "@/components/recommended-page";

vi.mock("next/navigation", () => ({ usePathname: () => "/recommended" }));
import { api } from "@/lib/api";
import type { RecommendedDayResponse } from "@/lib/contracts";

function baseResponse(overrides: Partial<RecommendedDayResponse> = {}): RecommendedDayResponse {
  return {
    date: "2026-12-17",
    timezone: "Africa/Lagos",
    global_default_threshold_pct: 80,
    policy_version: 1,
    odds_provider: {
      provider: "sportybet_direct",
      bookmaker: "sportybet_ng",
      bookmaker_name: "SportyBet NG",
      status: "OK",
      cached: false,
      fetched_at: "2026-12-17T09:30:00Z",
    },
    summary: {
      total_fixtures: 2,
      qualifying_fixtures: 2,
      recommended_fixtures: 1,
      total_recommendations: 2,
      qualifying_markets_evaluated: 5,
      odds_matched_markets: 3,
      probability_only_fixtures: 1,
    },
    fixtures: [
      {
        competition: {
          id: "c1",
          name: "Premier League",
          country: "England",
          continent: "Europe",
          division: 1,
          type: "LEAGUE",
          season: "2026/27",
          availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: true, team_stats: true },
          availability_status: "AVAILABLE",
          sources: {},
        },
        fixture: {
          id: "fix-1",
          kickoff_at: "2026-12-17T15:00:00Z",
          status: "SCHEDULED",
          lifecycle_state: "UPCOMING",
          home: { id: "h1", name: "Arsenal", crest_url: null },
          away: { id: "a1", name: "Chelsea", crest_url: null },
          home_score: null,
          away_score: null,
          result_score_basis: "UNKNOWN",
          venue: null,
          round: null,
          forecast_availability: "AVAILABLE",
          forecast: null,
          provider: null,
          provider_status: null,
          match_minute: null,
          added_time: null,
          period: null,
          last_successful_update: null,
          stale: false,
          goal_scorers: [],
          rivalry: null,
          version: 0,
          stale_after: null,
        },
        qualifying_markets_count: 5,
        odds_matched_count: 3,
        selections: [
          {
            market_id: "RESULT_1X2",
            market_name: "Match Result (1X2)",
            category: "MATCH_RESULT",
            selection_key: "HOME",
            selection_label: "Home win",
            probability: 0.82,
            probability_pct: 82.0,
            threshold_pct: 80.0,
            threshold_source: "GLOBAL_DEFAULT",
            model_id: "model-a",
            model_version: "v1",
            forecast_id: "fc-1",
            model_agreement_count: 1,
            decimal_odds: 2.20,
            bookmaker: "SportyBet NG",
            bookmaker_key: "sportybet_ng",
            odds_updated_at: "2026-12-17T09:25:00Z",
            implied_probability_pct: 45.45,
            estimated_ev_pct: 80.4,
            rank_position: 1,
            eligible_market_count: 5,
            odds_matched_count: 3,
            reasons: [
              "Qualifies at 82.0% under MatchForge's 80.0% High Probability Markets threshold (global default).",
              "Highest available SportyBet NG odds (2.20) among 3 odds-verified qualifying markets.",
            ],
            comparison_note: "Chosen ahead of Both Teams to Score (BTTS) — Yes (1.95 odds, 85.0% model probability).",
          },
          {
            market_id: "BTTS",
            market_name: "Both Teams to Score (BTTS)",
            category: "GOALS",
            selection_key: "YES",
            selection_label: "Yes",
            probability: 0.85,
            probability_pct: 85.0,
            threshold_pct: 80.0,
            threshold_source: "GLOBAL_DEFAULT",
            model_id: "model-a",
            model_version: "v1",
            forecast_id: "fc-1",
            model_agreement_count: 1,
            decimal_odds: 1.95,
            bookmaker: "SportyBet NG",
            bookmaker_key: "sportybet_ng",
            odds_updated_at: "2026-12-17T09:25:00Z",
            implied_probability_pct: 51.28,
            estimated_ev_pct: 65.75,
            rank_position: 2,
            eligible_market_count: 5,
            odds_matched_count: 3,
            reasons: [
              "Ranked #2 by SportyBet NG odds (1.95) among 3 odds-verified qualifying markets.",
            ],
          },
        ],
      },
    ],
    feature_picks: [
      {
        feature_key: "MATCH_RESULT",
        feature_label: "Match Result",
        selection_note: "Top qualifying prediction for this feature.",
        competition: {
          id: "c1",
          name: "Premier League",
          country: "England",
          continent: "Europe",
          division: 1,
          type: "LEAGUE",
          season: "2026/27",
          availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: true, team_stats: true },
          availability_status: "AVAILABLE",
          sources: {},
        },
        fixture: {
          id: "fix-1",
          kickoff_at: "2026-12-17T15:00:00Z",
          status: "SCHEDULED",
          lifecycle_state: "UPCOMING",
          home: { id: "h1", name: "Arsenal", crest_url: null },
          away: { id: "a1", name: "Chelsea", crest_url: null },
          home_score: null,
          away_score: null,
          result_score_basis: "UNKNOWN",
          venue: null,
          round: null,
          forecast_availability: "AVAILABLE",
          forecast: null,
          provider: null,
          provider_status: null,
          match_minute: null,
          added_time: null,
          period: null,
          last_successful_update: null,
          stale: false,
          goal_scorers: [],
          rivalry: null,
          version: 0,
          stale_after: null,
        },
        feature_candidate_count: 3,
        selection: {
          market_id: "RESULT_1X2",
          market_name: "Match Result (1X2)",
          category: "MATCH_RESULT",
          selection_key: "HOME",
          selection_label: "Home win",
          probability: 0.89,
          probability_pct: 89.0,
          threshold_pct: 80.0,
          threshold_source: "GLOBAL_DEFAULT",
          model_id: "model-a",
          model_version: "v1",
          forecast_id: "fc-1",
          model_agreement_count: 1,
          decimal_odds: 1.85,
          bookmaker: "SportyBet NG",
          bookmaker_key: "sportybet_ng",
          odds_updated_at: "2026-12-17T09:25:00Z",
          implied_probability_pct: 54.05,
          estimated_ev_pct: 64.65,
          rank_position: 1,
          eligible_market_count: 5,
          odds_matched_count: 3,
          reasons: [
            "Highest model probability (89.0%) among 3 odds-verified qualifying markets (SportyBet NG 1.85).",
          ],
        },
      },
    ],
    probability_only_fixtures: [
      {
        competition: {
          id: "c1",
          name: "Premier League",
          country: "England",
          continent: "Europe",
          division: 1,
          type: "LEAGUE",
          season: "2026/27",
          availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: true, team_stats: true },
          availability_status: "AVAILABLE",
          sources: {},
        },
        fixture: {
          id: "fix-2",
          kickoff_at: "2026-12-17T18:00:00Z",
          status: "SCHEDULED",
          lifecycle_state: "UPCOMING",
          home: { id: "h2", name: "Liverpool", crest_url: null },
          away: { id: "a2", name: "Everton", crest_url: null },
          home_score: null,
          away_score: null,
          result_score_basis: "UNKNOWN",
          venue: null,
          round: null,
          forecast_availability: "AVAILABLE",
          forecast: null,
          provider: null,
          provider_status: null,
          match_minute: null,
          added_time: null,
          period: null,
          last_successful_update: null,
          stale: false,
          goal_scorers: [],
          rivalry: null,
          version: 0,
          stale_after: null,
        },
        qualifying_markets_count: 2,
        reason_code: "FIXTURE_NOT_COVERED",
        reason: "No matching SportyBet NG event was found for this fixture.",
        top_probability_pct: 84.0,
        top_market_label: "Double Chance — Home or Draw (1X)",
      },
    ],
    ...overrides,
  };
}

describe("RecommendedPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders recommendations with SportyBet NG odds, probabilities, and Why this pick explanations", async () => {
    vi.spyOn(api, "recommendedDay").mockResolvedValue(baseResponse());

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    expect(screen.getAllByTestId("recommended-selection")).toHaveLength(2);
    expect(screen.getByText("2.20")).toBeInTheDocument();
    expect(screen.getByText("82.0%")).toBeInTheDocument();
    expect(screen.getByText("#1 of 5 eligible")).toBeInTheDocument();
    expect(screen.getAllByText("Why this pick?")).toHaveLength(2);
    expect(screen.getByText(/Chosen ahead of Both Teams to Score/)).toBeInTheDocument();
    expect(screen.getByText(/^England — Premier League ·/)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "England — Premier League" })).toBeInTheDocument();
    // A fixture without qualified odds is never listed, even if a response carries one.
    expect(baseResponse().probability_only_fixtures).toHaveLength(1);
    expect(screen.queryByText(/without verified SportyBet NG odds/)).not.toBeInTheDocument();
  });

  it("shows clear degraded banner when SportyBet NG Direct feed is unavailable", async () => {
    vi.spyOn(api, "recommendedDay").mockResolvedValue(
      baseResponse({
        odds_provider: {
          provider: "sportybet_direct",
          bookmaker: "sportybet_ng",
          bookmaker_name: "SportyBet NG",
          status: "EXPIRED",
          message: "subscription expired",
          cached: false,
        },
        summary: {
          total_fixtures: 1,
          qualifying_fixtures: 1,
          recommended_fixtures: 0,
          total_recommendations: 0,
          qualifying_markets_evaluated: 2,
          odds_matched_markets: 0,
          probability_only_fixtures: 1,
        },
        fixtures: [],
      }),
    );

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("SportyBet NG Direct feed unavailable"));
    expect(screen.getByText("No SportyBet NG verified recommendations")).toBeInTheDocument();
  });

  it("keeps confirmed picks and names the cause when a refresh fails, and labels a missing country", async () => {
    const response = baseResponse();
    response.odds_provider = { ...response.odds_provider, code: "timeout", cached: true };
    response.fixtures[0].competition = { ...response.fixtures[0].competition, country: "" };
    vi.spyOn(api, "recommendedDay").mockResolvedValue(response);
    render(<RecommendedPage />);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/last confirmed SportyBet NG odds.*took too long/));
    expect(screen.getAllByTestId("recommended-selection")).toHaveLength(2);
    expect(screen.getByText(/^Country unavailable — Premier League ·/)).toBeInTheDocument();
  });

  it("keeps Refresh odds enabled when clicking Today while already on today", async () => {
    vi.spyOn(api, "recommendedDay").mockResolvedValue(baseResponse());

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    const refreshButton = screen.getByRole("button", { name: "Refresh odds" });
    expect(refreshButton).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Today" }));

    expect(refreshButton).toBeEnabled();
  });

  it("shows fetch error when switching dates even if previous day data is loaded", async () => {
    vi.spyOn(api, "recommendedDay")
      .mockResolvedValueOnce(baseResponse())
      .mockRejectedValueOnce(new Error("Request failed: 500"));

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Next day" }));

    await waitFor(() => expect(screen.getByText("Request failed: 500")).toBeInTheDocument());
  });

  it("renders cross-market alignment summary when alignment metadata is present", async () => {
    const resp = baseResponse();
    resp.fixtures[0].selections[0].alignment = {
      market_compatibility_score: 0.85,
      independent_consensus_score: 0,
      contradiction_strength_score: 0,
      final_alignment_score: 0.76,
      compatible_count: 4,
      reinforcing_count: 2,
      narrow_conflict_count: 0,
      direct_contradiction_count: 0,
      supporting_family_count: 2,
      contradicting_family_count: 0,
      comparable_outcome_count: 4,
      independent_source_count: 1,
      single_source_dominated: true,
      eligible: true,
    };
    resp.fixtures[0].selections[1].alignment = {
      market_compatibility_score: 0.85,
      independent_consensus_score: 0.62,
      contradiction_strength_score: 0,
      final_alignment_score: 0.81,
      compatible_count: 4,
      reinforcing_count: 2,
      narrow_conflict_count: 0,
      direct_contradiction_count: 0,
      supporting_family_count: 2,
      contradicting_family_count: 0,
      comparable_outcome_count: 4,
      independent_source_count: 2,
      single_source_dominated: false,
      eligible: true,
    };
    vi.spyOn(api, "recommendedDay").mockResolvedValue(resp);

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getAllByTestId("recommended-alignment-summary")).toHaveLength(2));
    const summaries = screen.getAllByTestId("recommended-alignment-summary");
    expect(summaries[0]).toHaveTextContent(
      "Alignment 76% · 2 families · Single model · 0 conflicts",
    );
    expect(summaries[1]).toHaveTextContent(
      "Alignment 81% · 2 families · 2 independent models · 0 conflicts",
    );
  });

  it("switches between Standard Recommendations and One Pick per Feature without re-fetching and shows empty state when feature_picks is empty", async () => {
    const fetchSpy = vi.spyOn(api, "recommendedDay").mockResolvedValue(baseResponse());

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    expect(screen.getByTestId("tab-standard")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("tab-one-per-feature")).toHaveAttribute("aria-selected", "false");

    fireEvent.click(screen.getByTestId("tab-one-per-feature"));
    expect(screen.getByTestId("tab-one-per-feature")).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByTestId("feature-pick-card")).toHaveLength(1);
    expect(screen.getByText("Top qualifying prediction for this feature.")).toBeInTheDocument();
    expect(screen.queryByTestId("recommended-fixture-fix-1")).not.toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    // Empty state on One Pick per Feature when feature_picks is empty
    fetchSpy.mockResolvedValueOnce(baseResponse({ feature_picks: [] }));
    fireEvent.click(screen.getByRole("button", { name: "Next day" }));
    await waitFor(() => expect(screen.getByText("No feature picks available")).toBeInTheDocument());
  });

  it("renders independent PASS, FAIL, Void, Pending indicators and final score on settled recommendations, and hides them on non-final fixtures", async () => {
    const base = baseResponse();
    const settled = baseResponse({
      fixtures: [
        {
          ...base.fixtures[0],
          fixture: {
            ...base.fixtures[0].fixture,
            id: "fix-finished",
            status: "FINISHED",
            home_score: 2,
            away_score: 1,
            result_score_basis: "REGULATION_90",
          },
          selections: [
            { ...base.fixtures[0].selections[0], outcome: "WON" },
            { ...base.fixtures[0].selections[1], outcome: "LOST" },
          ],
        },
        {
          ...base.fixtures[0],
          fixture: {
            ...base.fixtures[0].fixture,
            id: "fix-postponed",
            status: "POSTPONED",
            home_score: null,
            away_score: null,
            result_score_basis: "UNKNOWN",
          },
          selections: [
            { ...base.fixtures[0].selections[0], outcome: "WON" },
          ],
        },
      ],
      feature_picks: [
        {
          ...base.feature_picks[0],
          fixture: {
            ...base.fixtures[0].fixture,
            id: "fix-finished",
            status: "FINISHED",
            home_score: 2,
            away_score: 1,
            result_score_basis: "REGULATION_90",
          },
          selection: { ...base.feature_picks[0].selection, outcome: "VOID" },
        },
      ],
    });
    vi.spyOn(api, "recommendedDay").mockResolvedValue(settled);

    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-finished")).toBeInTheDocument());
    expect(screen.getByText("FT 2–1")).toBeInTheDocument();

    const finishedCard = screen.getByTestId("recommended-fixture-fix-finished");
    const cards = finishedCard.querySelectorAll<HTMLElement>("[data-market-outcome]");
    expect(cards).toHaveLength(2);
    expect(cards[0].dataset.marketOutcome).toBe("WON");
    expect(cards[0].className).toContain("bg-emerald-950/35");
    expect(cards[1].dataset.marketOutcome).toBe("LOST");
    expect(cards[1].className).toContain("bg-rose-950/35");

    const badges = screen.getAllByTestId("market-outcome-badge");
    expect(badges.map((b) => b.textContent)).toEqual(["PASS", "FAIL"]);

    // Non-final fixture (POSTPONED) must not display PASS/FAIL badges even if outcome is set
    const postponedCard = screen.getByTestId("recommended-fixture-fix-postponed");
    expect(postponedCard.querySelectorAll("[data-testid='market-outcome-badge']")).toHaveLength(0);
    expect(postponedCard.querySelector("[data-market-outcome]")).toBeNull();

    // One Pick per Feature tab renders consistent Void indicator and score
    fireEvent.click(screen.getByTestId("tab-one-per-feature"));
    expect(screen.getByTestId("market-outcome-badge")).toHaveTextContent("Void");
    expect(screen.getByText("FT 2–1")).toBeInTheDocument();
  });

  it("supports Back to top in AppShell without resetting active tab or recommendation state", async () => {
    vi.spyOn(api, "recommendedDay").mockResolvedValue(baseResponse());
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
    vi.stubGlobal("scrollTo", vi.fn());
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false })));

    const { unmount } = render(
      <AppShell>
        <RecommendedPage />
      </AppShell>,
    );

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("tab-one-per-feature"));
    expect(screen.getByTestId("tab-one-per-feature")).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByTestId("feature-pick-card")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

    Object.defineProperty(window, "scrollY", { configurable: true, value: 350 });
    act(() => window.dispatchEvent(new Event("scroll")));

    fireEvent.click(screen.getByRole("button", { name: "Back to top" }));
    expect(window.scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(screen.getByTestId("tab-one-per-feature")).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByTestId("feature-pick-card")).toHaveLength(1);
    unmount();
  });

  it("preserves published order on odds refresh and renders DYNAMIC, TEMPORARILY_UNAVAILABLE, and LOCKED states", async () => {
    const base = baseResponse();
    const initial = baseResponse({
      snapshot_id: "snap-1",
      snapshot_status: "PUBLISHED",
      published_at: "2026-12-17T08:00:00Z",
      fixtures: [
        {
          ...base.fixtures[0],
          fixture: { ...base.fixtures[0].fixture, id: "fix-a" },
          selections: [
            {
              ...base.fixtures[0].selections[0],
              decimal_odds: 1.85,
              original_recommended_odds: 1.85,
              current_odds: 1.85,
              odds_lifecycle_state: "DYNAMIC",
            },
          ],
        },
        {
          ...base.fixtures[0],
          fixture: { ...base.fixtures[0].fixture, id: "fix-b" },
          selections: [
            {
              ...base.fixtures[0].selections[1],
              decimal_odds: 1.50,
              original_recommended_odds: 1.50,
              current_odds: 1.50,
              odds_lifecycle_state: "TEMPORARILY_UNAVAILABLE",
            },
          ],
        },
      ],
      feature_picks: [
        {
          ...base.feature_picks[0],
          selection: {
            ...base.feature_picks[0].selection,
            decimal_odds: 0,
            original_recommended_odds: undefined,
            locked_odds: undefined,
            odds_lifecycle_state: "LOCKED",
            odds_locked_at: "2026-12-17T15:00:00Z",
            odds_lock_reason: "FIXTURE_STARTED",
          },
        },
      ],
    });
    const refreshed = baseResponse({
      ...initial,
      fixtures: [
        {
          ...initial.fixtures[0],
          selections: [
            {
              ...initial.fixtures[0].selections[0],
              decimal_odds: 1.74,
              original_recommended_odds: 1.85,
              current_odds: 1.74,
              odds_lifecycle_state: "DYNAMIC",
            },
          ],
        },
        {
          ...initial.fixtures[1],
          selections: [
            {
              ...initial.fixtures[1].selections[0],
              decimal_odds: 2.40,
              original_recommended_odds: 1.50,
              locked_odds: 2.40,
              odds_lifecycle_state: "LOCKED",
              odds_locked_at: "2026-12-17T14:55:00Z",
            },
          ],
        },
      ],
    });

    const spy = vi.spyOn(api, "recommendedDay").mockResolvedValueOnce(initial).mockResolvedValueOnce(refreshed);
    render(<RecommendedPage />);

    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-a")).toBeInTheDocument());
    expect(screen.getByText("Odds unavailable")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh odds" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));

    // Published order (fix-a before fix-b) is preserved even though fix-b now has higher odds (2.40 > 1.74).
    const articles = screen.getAllByTestId(/^recommended-fixture-fix-/);
    expect(articles.map((el) => el.getAttribute("data-testid"))).toEqual([
      "recommended-fixture-fix-a",
      "recommended-fixture-fix-b",
    ]);
    expect(screen.getByText("Orig 1.85")).toBeInTheDocument();
    expect(screen.getByText("Locked")).toBeInTheDocument();

    // Feature pick with missing locked_odds displays "Unavailable" honestly without hiding the pick.
    fireEvent.click(screen.getByTestId("tab-one-per-feature"));
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
    expect(screen.getByTestId("odds-lifecycle-badge")).toHaveTextContent("Locked");
  });

  it("keeps GET strictly read-only, distinguishes lifecycle states, and triggers POST only on Evaluate", async () => {
    const notEvaluated = baseResponse({
      snapshot_status: "NOT_EVALUATED",
      fixtures: [],
      feature_picks: [],
      summary: {
        total_fixtures: 0,
        qualifying_fixtures: 0,
        recommended_fixtures: 0,
        total_recommendations: 0,
        qualifying_markets_evaluated: 0,
        odds_matched_markets: 0,
        probability_only_fixtures: 0,
      },
    });
    const getSpy = vi.spyOn(api, "recommendedDay").mockResolvedValue(notEvaluated);
    const evalSpy = vi.spyOn(api, "evaluateRecommendedDay").mockResolvedValue(baseResponse({
      snapshot_status: "PUBLISHED",
      snapshot_id: "snap-1",
      published_at: "2026-12-17T10:05:00Z",
    }));

    render(<RecommendedPage />);
    await waitFor(() => expect(screen.getByTestId("snapshot-not-evaluated")).toBeInTheDocument());
    expect(getSpy).toHaveBeenCalledTimes(1);
    expect(evalSpy).not.toHaveBeenCalled();

    // Navigating dates never triggers evaluateRecommendedDay.
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(2));
    expect(evalSpy).not.toHaveBeenCalled();

    // Clicking Evaluate Recommendations triggers POST once and renders both tabs.
    fireEvent.click(screen.getByTestId("evaluate-recommendations-btn"));
    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    expect(evalSpy).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("tab-one-per-feature"));
    expect(screen.getByTestId("feature-picks-grid")).toBeInTheDocument();
  });

  it("distinguishes FAILED, GENERATING, PUBLISHED_EMPTY, and UNAVAILABLE odds state", async () => {
    const failedResp = baseResponse({
      snapshot_status: "FAILED",
      failure_reason: "Odds provider timed out",
      fixtures: [],
      feature_picks: [],
      summary: {
        total_fixtures: 0,
        qualifying_fixtures: 0,
        recommended_fixtures: 0,
        total_recommendations: 0,
        qualifying_markets_evaluated: 0,
        odds_matched_markets: 0,
        probability_only_fixtures: 0,
      },
    });
    const emptyPublished = baseResponse({
      snapshot_status: "PUBLISHED_EMPTY",
      is_empty_snapshot: true,
      published_at: "2026-12-17T10:05:00Z",
      fixtures: [],
      feature_picks: [],
      summary: {
        total_fixtures: 12,
        qualifying_fixtures: 0,
        recommended_fixtures: 0,
        total_recommendations: 0,
        qualifying_markets_evaluated: 0,
        odds_matched_markets: 0,
        probability_only_fixtures: 0,
      },
    });

    vi.spyOn(api, "recommendedDay").mockResolvedValueOnce(failedResp);
    const evalSpy = vi.spyOn(api, "evaluateRecommendedDay").mockResolvedValueOnce(emptyPublished);

    render(<RecommendedPage />);
    await waitFor(() => expect(screen.getByTestId("snapshot-failed")).toBeInTheDocument());
    expect(screen.getByText(/Odds provider timed out/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("retry-evaluation-btn"));
    await waitFor(() => expect(screen.getByTestId("snapshot-published-empty")).toBeInTheDocument());
    expect(evalSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Evaluated — no eligible recommendations")).toBeInTheDocument();
  });

  it("renders a published item with UNAVAILABLE odds state without fabricating odds", async () => {
    const base = baseResponse({ snapshot_status: "PUBLISHED" });
    base.fixtures[0].selections[0] = {
      ...base.fixtures[0].selections[0],
      decimal_odds: 0,
      implied_probability_pct: 0,
      estimated_ev_pct: 0,
      odds_lifecycle_state: "UNAVAILABLE",
      odds_availability_note: "Odds state record unavailable.",
    };
    vi.spyOn(api, "recommendedDay").mockResolvedValue(base);

    render(<RecommendedPage />);
    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    expect(screen.getByText("Odds unavailable")).toBeInTheDocument();
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
  });

  it("renders Excluded Goals recommendations and effective minimum odds floor", async () => {
    const base = baseResponse({ min_recommended_odds: 1.08 });
    base.fixtures[0].selections = [
      {
        ...base.fixtures[0].selections[0],
        market_id: "EXCLUDED_TOTAL_GOALS",
        market_name: "Excluded Number of Goals",
        category: "GOALS",
        selection_key: "NOT_2",
        selection_label: "Not 2",
        decimal_odds: 1.28,
        probability: 0.84,
        probability_pct: 84.0,
      },
    ];
    vi.spyOn(api, "recommendedDay").mockResolvedValue(base);

    render(<RecommendedPage />);
    await waitFor(() => expect(screen.getByTestId("recommended-fixture-fix-1")).toBeInTheDocument());
    expect(screen.getByText(/Min odds 1\.08\+/)).toBeInTheDocument();
    expect(screen.getByText("Excluded Number of Goals")).toBeInTheDocument();
    expect(screen.getByText("Not 2")).toBeInTheDocument();
  });

  it("shows an empty state, not an error, when no pick has qualified odds, identifies SportyBet NG Direct, and never mentions retired providers", async () => {
    const staleResp = baseResponse({
      odds_provider: {
        provider: "sportybet_direct",
        bookmaker: "sportybet_ng",
        bookmaker_name: "SportyBet NG",
        status: "OK",
        cached: false,
        fetched_at: "2026-12-17T09:30:00Z",
      },
      summary: {
        total_fixtures: 1,
        qualifying_fixtures: 1,
        recommended_fixtures: 0,
        total_recommendations: 0,
        qualifying_markets_evaluated: 2,
        odds_matched_markets: 0,
        probability_only_fixtures: 1,
      },
      fixtures: [],
      feature_picks: [],
      probability_only_fixtures: [
        {
          ...baseResponse().probability_only_fixtures[0],
          reason_code: "STALE_ODDS",
          reason: "SportyBet NG odds were older than the freshness threshold.",
        },
      ],
    });
    vi.spyOn(api, "recommendedDay").mockResolvedValue(staleResp);

    const { container } = render(<RecommendedPage />);
    await waitFor(() => expect(screen.getByText("No SportyBet NG verified recommendations")).toBeInTheDocument());
    expect(screen.getByText(/High Probability Markets · SportyBet NG \(Direct\)/)).toBeInTheDocument();
    expect(screen.getByText(/none has a current SportyBet NG price of 1\.08 or higher/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(container.textContent ?? "").not.toMatch(/oddsrelay|oddfeeds/i);
  });
});
