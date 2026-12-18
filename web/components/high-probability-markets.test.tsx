import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { ExpandedFixture } from "@/components/expanded-fixture";
import { HighProbabilityMarketsPanel } from "@/components/high-probability-markets-panel";
import { MarketThresholdsConsole } from "@/components/admin/market-thresholds-console";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";
import { parseFixtureGroups, type MarketThresholdsView } from "@/lib/contracts";
import record from "@/lib/fixtures/forecast-interpretation-v1.json";
import { committedChange, FakeEventSource } from "@/test-utils/fake-event-source";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ refresh: vi.fn(), push: vi.fn(), replace: vi.fn() }),
}));

const competition = {
  id: "league-1",
  name: "Premier League",
  country: "England",
  continent: "Europe",
  division: 1,
  type: "LEAGUE",
  season: "2026",
  availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false },
  availability_status: "FORECAST_AVAILABLE",
  sources: { fixtures: ["api_football"] },
};

const qualifyingFixtureRaw = {
  id: "fixture-qual",
  kickoff_at: "2026-12-15T15:00:00Z",
  status: "SCHEDULED",
  home: { id: "home", name: "Arsenal", crest_url: null },
  away: { id: "away", name: "Chelsea", crest_url: null },
  home_score: null,
  away_score: null,
  venue: "Emirates Stadium",
  round: "Round 16",
  forecast_availability: "FORECAST_AVAILABLE",
  forecast: {
    id: "forecast-1",
    expected_home_goals: 1.8,
    expected_away_goals: 0.9,
    probabilities: { home: 0.58, draw: 0.24, away: 0.18 },
  },
  rivalry: {
    id: "london-derby",
    name: "London derby",
    kind: "DERBY",
    types: ["SAME_CITY"],
    summary: "London derby",
  },
  high_probability_markets: { qualifying_count: 2, policy_version: 1 },
};

const plainFixtureRaw = {
  ...qualifyingFixtureRaw,
  id: "fixture-plain",
  away: { id: "away-2", name: "Brentford", crest_url: null },
  rivalry: null,
  high_probability_markets: null,
};

const highProbPayload = {
  fixture_id: "fixture-qual",
  qualifying_count: 2,
  global_default_threshold_pct: 80.0,
  policy_version: 1,
  evaluated_at: "2026-12-15T10:00:00Z",
  markets: [
    {
      market_id: "TOTAL_GOALS_1_5",
      market_name: "Over/Under 1.5 Goals",
      category: "GOALS",
      selection_key: "OVER",
      selection_label: "Over 1.5",
      probability: 0.87,
      probability_pct: 87.0,
      threshold_pct: 80.0,
      threshold_source: "GLOBAL_DEFAULT",
      model_id: "MVP_FORECAST",
      model_version: "transferable-rolling-goals-poisson-v1-rolling10-v2",
      forecast_id: "forecast-1",
      predicted_at: "2026-12-15T06:00:00Z",
      freshness: "24H",
      bookmaker_odds: null,
    },
    {
      market_id: "DOUBLE_CHANCE",
      market_name: "Double Chance",
      category: "MATCH_RESULT",
      selection_key: "HOME_OR_DRAW",
      selection_label: "Home or Draw (1X)",
      probability: 0.825,
      probability_pct: 82.5,
      threshold_pct: 80.0,
      threshold_source: "GLOBAL_DEFAULT",
      model_id: "MVP_FORECAST",
      model_version: "transferable-rolling-goals-poisson-v1-rolling10-v2",
      forecast_id: "forecast-1",
      predicted_at: "2026-12-15T06:00:00Z",
      freshness: "24H",
      bookmaker_odds: null,
    },
  ],
};

function okJson(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

describe("High-Probability Markets Discovery UI", () => {
  beforeEach(() => {
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return okJson([]);
      if (url.includes("/v1/fixtures?")) {
        return okJson({ groups: [{ competition, fixtures: [qualifyingFixtureRaw, plainFixtureRaw] }], checkpoint: "v1;fixtures:2026-12-15=1" });
      }
      if (url.includes("/high-probability-markets")) {
        return okJson(url.includes("fixture-qual") ? highProbPayload : { ...highProbPayload, fixture_id: "fixture-plain", qualifying_count: 0, markets: [] });
      }
      if (url.includes("/interpretation")) return okJson({ fixture_id: "fixture-qual", forecast_id: "forecast-1", status: "AVAILABLE", interpretation: { ...record, fixture_id: "fixture-qual", forecast_id: "forecast-1" } });
      if (url.includes("/forecasts/")) return okJson({ ...qualifyingFixtureRaw.forecast, fixture_id: "fixture-qual", model_label: "MVP_FORECAST", model_algorithm_version: "v1", created_at: "2026-12-15T06:00:00Z", football_cutoff: "2026-12-15T06:00:00Z", knowledge_cutoff: "2026-12-15T06:00:00Z", knowledge_mode: "bitemporal", publication_mode: "MVP_OWNER_AUTHORIZED", score_matrix: [{ home_goals: 1, away_goals: 0, probability: 0.14 }] });
      if (url.includes("/context")) return okJson({ fixture_id: "fixture-qual", home_form: [], away_form: [], h2h: [], h2h_summary: { meetings: 0, home_wins: 0, draws: 0, away_wins: 0, home_goals: 0, away_goals: 0 }, home_team_statistics: null, away_team_statistics: null, standings: [], data_availability: { recent_form: false, h2h: false, standings: false, team_stats: false } });
      if (url.includes("/live")) return okJson({ fixture_id: "fixture-qual", status: "SCHEDULED", home: qualifyingFixtureRaw.home, away: qualifyingFixtureRaw.away, home_score: null, away_score: null, match_minute: null, added_time: null, period: null, events: [], statistics: [], availability: { score: false, events: false, statistics: false }, partial: false });
      return okJson({});
    }));
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("refetches fixture markers when a committed SSE threshold invalidation event arrives", async () => {
    vi.useFakeTimers();
    try {
      let callCount = 0;
      vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/v1/competitions")) return okJson({ competitions: [] });
        if (url.includes("/v1/fixtures?")) {
          callCount += 1;
          const count = url.includes("fixtures=fixture-qual") || callCount > 1 ? 2 : 1;
          return okJson({
            groups: [{
              competition,
              fixtures: [{
                ...qualifyingFixtureRaw,
                version: count,
                high_probability_markets: { qualifying_count: count, policy_version: count },
              }],
            }],
            checkpoint: `v1;fixtures:2026-12-15=${count}`,
          });
        }
        return okJson({});
      }));

      await act(async () => { render(<FixtureExplorer initialDate="2026-12-15" />); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(screen.getByLabelText("High-Probability Markets: 1")).toBeTruthy();
      expect(FakeEventSource.instances.length).toBeGreaterThanOrEqual(1);

      act(() => {
        FakeEventSource.latest().emit("change", committedChange("fixtures:2026-12-15", 2, {
          entity_type: "fixture",
          entity_id: "fixture-qual",
          version: 2,
          previous_version: 1,
          changes: ["thresholds"],
          invalidates: ["high_probability_markets"],
          payload: {},
        }));
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(300); });
      expect(screen.getByLabelText("High-Probability Markets: 2")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("renders compact inline indicator next to away team inside .teams without altering layout or revealing market details", async () => {
    const longTeamsFixture = {
      ...qualifyingFixtureRaw,
      home: { id: "home-long", name: "Asociación Deportiva Tarma Metropolitana", crest_url: null },
      away: { id: "away-long", name: "Club Atlético Independiente de Avellaneda", crest_url: null },
    };
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return okJson([]);
      if (url.includes("/v1/fixtures?")) {
        return okJson({ groups: [{ competition, fixtures: [longTeamsFixture, plainFixtureRaw] }], checkpoint: "v1;fixtures:2026-12-15=1" });
      }
      return okJson({});
    }));

    render(<FixtureExplorer initialDate="2026-12-15" />);
    const indicator = await screen.findByLabelText("High-Probability Markets: 2");
    expect(screen.getAllByTestId("high-probability-indicator")).toHaveLength(1);
    expect(indicator.textContent).toBe("2");
    expect(indicator.className).not.toContain("col-span-full");
    expect(indicator.closest(".away-team")).not.toBeNull();
    expect(indicator.closest(".teams")).not.toBeNull();
    expect(indicator.closest(".xg")).toBeNull();

    const qualRow = indicator.closest("article.fixture")!;
    const teamsEl = qualRow.querySelector(".teams")!;
    expect(teamsEl.textContent).toContain("Asociación Deportiva Tarma Metropolitana");
    expect(teamsEl.textContent).toContain("Club Atlético Independiente de Avellaneda");
    expect(screen.getByText("Derby")).toBeTruthy();
    expect(screen.queryByText("Over/Under 1.5 Goals")).toBeNull();
    expect(screen.queryByText("87.00%")).toBeNull();
  });

  it("renders conditional High-Probability Markets tab and auto-selects it only for qualifying fixtures", async () => {
    const [group] = parseFixtureGroups({ groups: [{ competition, fixtures: [qualifyingFixtureRaw, plainFixtureRaw] }] });
    const [qualFixture, plainFixture] = group.fixtures;

    const { unmount } = render(<ExpandedFixture fixture={qualFixture} competition={group.competition} />);
    const hpTab = await screen.findByRole("tab", { name: "High-Probability Markets" });
    expect(hpTab.getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tab", { name: "Overview" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Markets" })).toBeTruthy();

    await screen.findByText("Over/Under 1.5 Goals");
    expect(screen.getByText("Over 1.5")).toBeTruthy();
    expect(screen.getByText("87.00%")).toBeTruthy();
    expect(screen.getByText("82.50%")).toBeTruthy();
    expect(screen.getAllByText("Unavailable").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/an 80% default does not imply 80% historical accuracy/i)).toBeTruthy();
    unmount();

    render(<ExpandedFixture fixture={plainFixture} competition={group.competition} />);
    await waitFor(() => {
      expect(screen.queryByRole("tab", { name: "High-Probability Markets" })).toBeNull();
    });
    expect(screen.getByRole("tab", { name: "Overview" }).getAttribute("aria-selected")).toBe("true");
  });

  it("hides outcome fraction and colours for upcoming, live, and pending finished fixtures, and shows 6/6, 4/6, 2/6, 0/6 when settled", async () => {
    const upcomingFixture = { ...qualifyingFixtureRaw, id: "f-up", status: "SCHEDULED", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: null } };
    const liveFixture = { ...qualifyingFixtureRaw, id: "f-live", status: "LIVE", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: { status: "SETTLED", won_count: 6, eligible_count: 6, void_count: 0 } } };
    const pendingFinished = { ...qualifyingFixtureRaw, id: "f-pend", status: "FINISHED", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: null } };
    const settled6 = { ...qualifyingFixtureRaw, id: "f-6", status: "FINISHED", home_score: 2, away_score: 1, result_score_basis: "REGULATION_90", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: { status: "SETTLED", won_count: 6, eligible_count: 6, void_count: 0 } } };
    const settled4 = { ...qualifyingFixtureRaw, id: "f-4", status: "FINISHED", home_score: 2, away_score: 0, result_score_basis: "REGULATION_90", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: { status: "SETTLED", won_count: 4, eligible_count: 6, void_count: 0 } } };
    const settled2 = { ...qualifyingFixtureRaw, id: "f-2", status: "FINISHED", home_score: 1, away_score: 0, result_score_basis: "REGULATION_90", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: { status: "SETTLED", won_count: 2, eligible_count: 6, void_count: 0 } } };
    const settled0 = { ...qualifyingFixtureRaw, id: "f-0", status: "FINISHED", home_score: 0, away_score: 1, result_score_basis: "REGULATION_90", high_probability_markets: { qualifying_count: 6, policy_version: 1, outcome: { status: "SETTLED", won_count: 0, eligible_count: 6, void_count: 0 } } };

    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return okJson([]);
      if (url.includes("/v1/fixtures?")) {
        return okJson({ groups: [{ competition, fixtures: [upcomingFixture, liveFixture, pendingFinished, settled6, settled4, settled2, settled0] }], checkpoint: "v1;fixtures:2026-12-15=1" });
      }
      return okJson({});
    }));

    render(<FixtureExplorer initialDate="2026-12-15" />);
    const indicators = await screen.findAllByTestId("high-probability-indicator");
    expect(indicators.map((el) => el.textContent)).toEqual(["6", "6", "6", "6/6", "4/6", "2/6", "0/6"]);
  });

  it("applies green, red, and neutral styling per settled market option, normalizes BTTS naming, and updates on result correction", async () => {
    vi.useFakeTimers();
    try {
      let corrected = false;
      vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/v1/competitions")) return okJson([]);
        if (url.includes("/v1/fixtures?")) {
          return okJson({
            groups: [{
              competition,
              fixtures: [{
                ...qualifyingFixtureRaw,
                id: "f-settled",
                status: "FINISHED",
                home_score: corrected ? 0 : 2,
                away_score: corrected ? 1 : 1,
                result_score_basis: "REGULATION_90",
                version: corrected ? 2 : 1,
                high_probability_markets: {
                  qualifying_count: 4,
                  policy_version: 1,
                  outcome: { status: "SETTLED", won_count: corrected ? 1 : 3, eligible_count: 3, void_count: 1 },
                },
              }],
            }],
            checkpoint: `v1;fixtures:2026-12-15=${corrected ? 2 : 1}`,
          });
        }
        if (url.includes("/high-probability-markets")) {
          return okJson({
            fixture_id: "f-settled",
            qualifying_count: 4,
            global_default_threshold_pct: 80.0,
            policy_version: 1,
            evaluated_at: "2026-12-15T18:00:00Z",
            outcome: { status: "SETTLED", won_count: corrected ? 1 : 3, eligible_count: 3, void_count: 1 },
            markets: [
              { ...highProbPayload.markets[0], market_id: "BTTS", market_name: "Team to Score", selection_key: "YES", selection_label: "Yes", outcome: corrected ? "LOST" : "WON" },
              { ...highProbPayload.markets[0], market_id: "TEAM_TO_SCORE", market_name: "Team to score", selection_key: "HOME_YES", selection_label: "Arsenal to score — Yes", outcome: corrected ? "LOST" : "WON" },
              { ...highProbPayload.markets[0], market_id: "RESULT_1X2", market_name: "Match Result (1X2)", selection_key: "AWAY", selection_label: "Away win", outcome: corrected ? "WON" : "LOST" },
              { ...highProbPayload.markets[0], market_id: "DRAW_NO_BET", market_name: "Draw no bet", selection_key: "HOME", selection_label: "Home win", outcome: "VOID" },
            ],
          });
        }
        if (url.includes("/interpretation")) return okJson({ fixture_id: "f-settled", forecast_id: "forecast-1", status: "AVAILABLE", interpretation: { ...record, fixture_id: "f-settled", forecast_id: "forecast-1" } });
        if (url.includes("/forecasts/")) return okJson({ ...qualifyingFixtureRaw.forecast, fixture_id: "f-settled", model_label: "MVP_FORECAST", model_algorithm_version: "v1", created_at: "2026-12-15T06:00:00Z", football_cutoff: "2026-12-15T06:00:00Z", knowledge_cutoff: "2026-12-15T06:00:00Z", knowledge_mode: "bitemporal", publication_mode: "MVP_OWNER_AUTHORIZED", score_matrix: [{ home_goals: 1, away_goals: 0, probability: 0.14 }] });
        if (url.includes("/context")) return okJson({ fixture_id: "f-settled", home_form: [], away_form: [], h2h: [], h2h_summary: { meetings: 0, home_wins: 0, draws: 0, away_wins: 0, home_goals: 0, away_goals: 0 }, home_team_statistics: null, away_team_statistics: null, standings: [], data_availability: { recent_form: false, h2h: false, standings: false, team_stats: false } });
        if (url.includes("/live")) return okJson({ fixture_id: "f-settled", status: "FINISHED", home: qualifyingFixtureRaw.home, away: qualifyingFixtureRaw.away, home_score: corrected ? 0 : 2, away_score: corrected ? 1 : 1, match_minute: null, added_time: null, period: "FULL_TIME", events: [], statistics: [], availability: { score: true, events: false, statistics: false }, partial: false });
        return okJson({});
      }));

      await act(async () => { render(<FixtureExplorer initialDate="2026-12-15" />); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });

      const indicator = screen.getByTestId("high-probability-indicator");
      expect(indicator.textContent).toBe("3/3");

      await act(async () => {
        fireEvent.click(indicator.closest("button")!);
        await vi.advanceTimersByTimeAsync(1);
      });

      expect(screen.getByText("Both Teams to Score (BTTS)")).toBeTruthy();
      expect(screen.getByText("Team to score")).toBeTruthy();
      expect(screen.getByText("Arsenal to score — Yes")).toBeTruthy();

      const cardsBefore = document.querySelectorAll<HTMLElement>("[data-market-outcome]");
      expect(cardsBefore).toHaveLength(4);
      expect(cardsBefore[0].dataset.marketOutcome).toBe("WON");
      expect(cardsBefore[0].className).toContain("bg-emerald-950/35");
      expect(cardsBefore[2].dataset.marketOutcome).toBe("LOST");
      expect(cardsBefore[2].className).toContain("bg-rose-950/35");
      expect(cardsBefore[3].dataset.marketOutcome).toBe("VOID");
      expect(cardsBefore[3].className).toContain("bg-mf-container");

      // Corrected result arrives via SSE -> updates fraction and flips colours
      corrected = true;
      act(() => {
        FakeEventSource.latest().emit("change", committedChange("fixtures:2026-12-15", 2, {
          entity_type: "fixture",
          entity_id: "f-settled",
          version: 2,
          previous_version: 1,
          changes: ["score"],
          invalidates: ["fixture"],
          payload: {},
        }));
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(300); });

      expect(screen.getByTestId("high-probability-indicator").textContent).toBe("1/3");
      const cardsAfter = document.querySelectorAll<HTMLElement>("[data-market-outcome]");
      expect(cardsAfter[0].dataset.marketOutcome).toBe("LOST");
      expect(cardsAfter[0].className).toContain("bg-rose-950/35");
      expect(cardsAfter[2].dataset.marketOutcome).toBe("WON");
      expect(cardsAfter[2].className).toContain("bg-emerald-950/35");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("MarketThresholdsConsole", () => {
  const initialView: MarketThresholdsView = {
    global: {
      default_threshold_pct: 80,
      min_recommended_odds: 1.08,
      version: 1,
      updated_at: "2026-12-15T09:00:00Z",
      updated_by: "system",
      change_reason: "Initial global default threshold (80%)",
    },
    markets: [
      {
        market_id: "BTTS",
        display_name: "Both Teams to Score (BTTS)",
        category: "GOALS",
        aliases: ["GG/NG"],
        prediction_enabled: true,
        support_status: "PREDICTION_ENABLED",
        external_normalization_supported: true,
        settlement_supported: true,
        producing_models: ["transferable-rolling-goals-poisson-v1"],
        deprecated: false,
        inconsistencies: [],
        effective_threshold_pct: 80,
        override_threshold_pct: null,
        is_overridden: false,
        override_version: 0,
        threshold_updated_at: "2026-12-15T09:00:00Z",
        threshold_updated_by: "system",
      },
      {
        market_id: "CORNERS_TOTAL",
        display_name: "Corners Total",
        category: "CORNERS",
        aliases: ["Total Corners"],
        prediction_enabled: false,
        support_status: "RESEARCH_ONLY",
        external_normalization_supported: false,
        settlement_supported: false,
        producing_models: [],
        deprecated: false,
        inconsistencies: [],
        effective_threshold_pct: 80,
        override_threshold_pct: null,
        is_overridden: false,
        override_version: 0,
        threshold_updated_at: "2026-12-15T09:00:00Z",
        threshold_updated_by: "system",
      },
    ],
    history: [
      {
        event_id: "11111111-1111-4111-8111-111111111111",
        scope: "GLOBAL_DEFAULT",
        action: "SET_GLOBAL_DEFAULT",
        previous_threshold_pct: 80,
        new_threshold_pct: 75,
        previous_effective_pct: 80,
        new_effective_pct: 75,
        actor_id: "owner",
        change_reason: "Test",
        affected_markets_count: 1,
        created_at: "2026-12-15T09:30:00Z",
      },
    ],
  };

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("filters markets, validates inputs, and saves threshold updates", async () => {
    const fetchMock = vi.fn(() => okJson({
      ...initialView,
      global: { ...initialView.global, default_threshold_pct: 75, version: 2 },
    }));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <OwnerSessionProvider initialExpiry={new Date(Date.now() + 600_000).toISOString()}>
        <MarketThresholdsConsole initialData={initialView} />
      </OwnerSessionProvider>,
    );

    expect(screen.getByText("Both Teams to Score (BTTS)")).toBeTruthy();
    expect(screen.getByText("Corners Total")).toBeTruthy();

    // Search filter narrows catalogue and shows Clear filters when nothing matches
    fireEvent.change(screen.getByLabelText("Search markets"), { target: { value: "BTTS" } });
    expect(screen.getByText("Both Teams to Score (BTTS)")).toBeTruthy();
    expect(screen.queryByText("Corners Total")).toBeNull();

    fireEvent.change(screen.getByLabelText("Search markets"), { target: { value: "NON_EXISTENT_MARKET_XYZ" } });
    expect(screen.getByText(/No markets match the current filters/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByText("Corners Total")).toBeTruthy();

    // Invalid global threshold (> 100) is rejected client-side without calling fetch
    const globalInput = screen.getByLabelText("Global default threshold percentage");
    fireEvent.change(globalInput, { target: { value: "105" } });
    fireEvent.click(screen.getByRole("button", { name: "Save global default" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();

    // Valid global threshold calls POST /admin/api/market-thresholds/global
    fireEvent.change(globalInput, { target: { value: "75" } });
    fireEvent.click(screen.getByRole("button", { name: "Save global default" }));
      await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/admin/api/market-thresholds/global",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });
});

describe("Manual High-Probability Settlement & Partial/Void Visuals", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("triggers manual settlement button, prevents duplicate clicks, and reports successes and unresolved fixtures", async () => {
    vi.stubGlobal("EventSource", FakeEventSource);
    let postCalls = 0;
    let pollCalls = 0;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return okJson([]);
      if (url.includes("/v1/fixtures?")) {
        return okJson({ groups: [{ competition, fixtures: [qualifyingFixtureRaw] }], checkpoint: "v1;fixtures:2026-12-15=1" });
      }
      if (url.endsWith("/v1/high-probability-settlement") && init?.method === "POST") {
        postCalls += 1;
        return okJson({ run_id: "hp-run-42", status: "RUNNING", requested_at: "2026-12-16T01:00:00Z" });
      }
      if (url.endsWith("/v1/high-probability-settlement")) {
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      if (url.includes("/v1/high-probability-settlement/hp-run-42")) {
        pollCalls += 1;
        return okJson({
          run_id: "hp-run-42",
          status: "SUCCEEDED",
          requested_at: "2026-12-16T01:00:00Z",
          summary: {
            enqueued: 3,
            fixtures_scanned: 3,
            fixtures_settled: 2,
            fixtures_pending: 1,
            fixtures_failed: 0,
            predictions_settled: 11,
            predictions_won: 9,
            predictions_lost: 2,
            predictions_void: 0,
            predictions_pending: 12,
            failed_fixtures: [
              { fixture_id: "f-levski", label: "Levski Sofia vs Ludogorets", reason: "QUALIFIED_SCORE_UNAVAILABLE" },
            ],
          },
        });
      }
      return okJson({});
    }));

    render(<FixtureExplorer initialDate="2026-12-15" />);
    const btn = await screen.findByRole("button", { name: "Settle High-Probability Predictions" });
    fireEvent.click(btn);
    expect(btn.hasAttribute("disabled")).toBe(true);
    fireEvent.click(btn);
    expect(postCalls).toBe(1);

    await waitFor(() => {
      expect(pollCalls).toBeGreaterThanOrEqual(1);
    }, { timeout: 3000 });
    expect(await screen.findByText(/Processed 3 fixtures · 2 settled \(11 predictions: 9 won, 2 lost\)/i)).toBeTruthy();
    expect(screen.getByText(/Levski Sofia vs Ludogorets \(QUALIFIED_SCORE_UNAVAILABLE\)/i)).toBeTruthy();
  });

  it("renders settled green/red rows alongside pending and void badges excluded from the denominator", () => {
    const partialData = {
      ...highProbPayload,
      qualifying_count: 4,
      outcome: { status: "SETTLED" as const, won_count: 1, eligible_count: 2, void_count: 1, pending_count: 1 },
      markets: [
        { ...highProbPayload.markets[0], outcome: "WON" as const },
        { ...highProbPayload.markets[1], outcome: "LOST" as const },
        { ...highProbPayload.markets[0], market_id: "DRAW_NO_BET", market_name: "Draw No Bet", selection_key: "HOME", selection_label: "Home", outcome: "VOID" as const },
        { ...highProbPayload.markets[0], market_id: "CORNERS_TOTAL", market_name: "Corners Total", selection_key: "OVER_8_5", selection_label: "Over 8.5", outcome: "PENDING" as const },
      ],
    };

    const { container } = render(
      <HighProbabilityMarketsPanel
        data={partialData}
        fixtureStatus="FINISHED"
        loading={false}
        error={null}
        retry={() => {}}
      />,
    );

    expect(screen.getByText("1/2")).toBeTruthy();
    expect(screen.getByText("Void")).toBeTruthy();
    expect(screen.getByText("Pending")).toBeTruthy();
    expect(container.querySelectorAll('[data-market-outcome="WON"]').length).toBe(1);
    expect(container.querySelectorAll('[data-market-outcome="LOST"]').length).toBe(1);
    expect(container.querySelectorAll('[data-market-outcome="VOID"]').length).toBe(1);
    expect(container.querySelectorAll('[data-market-outcome="PENDING"]').length).toBe(1);
  });

  it("renders Minimum Odds for Recommended Page with default 1.08, validates input, and submits updates", async () => {
    const view = {
      global: {
        default_threshold_pct: 80,
        min_recommended_odds: 1.08,
        version: 1,
        updated_at: "2026-12-18T10:00:00Z",
        updated_by: "system",
        change_reason: null,
      },
      markets: [],
      history: [],
    };
    const fetchMock = vi.fn().mockResolvedValue(okJson({
      ...view,
      global: { ...view.global, min_recommended_odds: 1.15, version: 2 },
    }));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <OwnerSessionProvider initialExpiry={new Date(Date.now() + 600_000).toISOString()}>
        <MarketThresholdsConsole initialData={view} />
      </OwnerSessionProvider>,
    );
    const input = screen.getByLabelText("Minimum Odds for Recommended Page") as HTMLInputElement;
    expect(input.value).toBe("1.08");

    fireEvent.change(input, { target: { value: "0.95" } });
    fireEvent.click(screen.getByRole("button", { name: "Save minimum odds" }));
    expect(await screen.findByText(/Minimum odds must be between 1\.01 and 100\.00/i)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "1.15" } });
    fireEvent.click(screen.getByRole("button", { name: "Save minimum odds" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/admin/api/market-thresholds/recommended-min-odds",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });
});
