import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { ExpandedFixture } from "@/components/expanded-fixture";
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
    FakeEventSource.instances = [];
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
});

describe("MarketThresholdsConsole", () => {
  const initialView: MarketThresholdsView = {
    global: {
      default_threshold_pct: 80,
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
