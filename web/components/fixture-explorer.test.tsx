import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { parseFixtureGroups, parseForecast } from "@/lib/contracts";
import { ExpandedFixture } from "@/components/expanded-fixture";
import record from "@/lib/fixtures/forecast-interpretation-v1.json";
import { committedChange, FakeEventSource } from "@/test-utils/fake-event-source";

const competition = {
  id: "league-1", name: "Premier League", country: "England", continent: "Europe", division: 1,
  type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false },
  availability_status: "FORECAST_AVAILABLE", sources: { fixtures: ["api_football"] },
};

const fixture = {
  id: "fixture-1", kickoff_at: "2026-09-29T15:00:00Z", status: "SCHEDULED", home: { id: "home", name: "Arsenal", crest_url: null },
  away: { id: "away", name: "Chelsea", crest_url: null }, home_score: null, away_score: null, venue: "Emirates Stadium", round: "Round 6",
  forecast_availability: "FORECAST_AVAILABLE", forecast: { id: "forecast-1", expected_home_goals: 1.5, expected_away_goals: 1.1, probabilities: { home: .46, draw: .27, away: .27 } },
};

const forecast = { ...fixture.forecast, probabilities: { ...fixture.forecast.probabilities, total_over_2_5: .51, total_under_2_5: .49, btts_yes: .55, home_clean_sheet: .33, away_clean_sheet: .22 }, fixture_id: fixture.id, model_label: "MVP_FORECAST", model_algorithm_version: "transferable-rolling-goals-poisson-v1", created_at: "2026-09-29T06:00:00Z", football_cutoff: "2026-09-29T06:00:00Z", knowledge_cutoff: "2026-09-29T06:00:00Z", knowledge_mode: "bitemporal", publication_mode: "MVP_OWNER_AUTHORIZED", score_matrix: [{ home_goals: 1, away_goals: 0, probability: .14 }] };
const interpretation = { fixture_id: fixture.id, forecast_id: "forecast-1", status: "AVAILABLE", interpretation: { ...record, fixture_id: fixture.id, forecast_id: "forecast-1" } };
const forecastRequests = () => vi.mocked(fetch).mock.calls.filter(([input]) => /\/forecasts\/[^/]+$/.test(String(input))).length;
const context = { fixture_id: fixture.id, home_form: [], away_form: [], h2h: [], h2h_summary: { meetings: 0, home_wins: 0, draws: 0, away_wins: 0, home_goals: 0, away_goals: 0 }, home_team_statistics: null, away_team_statistics: null, standings: [], data_availability: { recent_form: false, h2h: false, standings: false, team_stats: false } };
const liveMatch = {
  fixture_id: fixture.id, status: "FINISHED", home: fixture.home, away: fixture.away,
  home_score: 2, away_score: 1, match_minute: null, added_time: null, period: "FULL_TIME",
  events: [{ id: "pitchapi:1", type: "GOAL", team_id: fixture.home.id, team_side: "HOME", player_id: "p1", player_name: "Saka", minute: 14, added_time: 0, period: "FirstHalf", own_goal: false, penalty: false, disallowed: false, provider: "pitchapi" }],
  statistics: [{ metric: "possession", label: "Ball possession", period: "FULL_MATCH", home: 55, away: 45, unit: "percent", original_field: "ball_possession", available: true }],
  score_source: { provider: "pitchapi", provider_match_id: "m_123456", observed_at: "2026-09-29T17:00:00Z", last_fetched_at: "2026-09-29T17:00:00Z", stale: false },
  event_source: { provider: "pitchapi", provider_match_id: "m_123456", observed_at: "2026-09-29T17:00:00Z", last_fetched_at: "2026-09-29T17:00:00Z", stale: false },
  statistics_source: { provider: "pitchapi", provider_match_id: "m_123456", observed_at: "2026-09-29T17:00:00Z", last_fetched_at: "2026-09-29T17:00:00Z", stale: false },
  availability: { score: true, events: true, statistics: true }, partial: false,
};

function memoryStorage() {
  const items = new Map<string, string>();
  return { getItem: (key: string) => items.get(key) ?? null, setItem: (key: string, value: string) => { items.set(key, value); }, removeItem: (key: string) => { items.delete(key); }, clear: () => items.clear() };
}

describe("FixtureExplorer rivalries", () => {
  const derby = { id: "north-london-derby", name: "North London derby", kind: "DERBY", types: ["SAME_CITY"], summary: "Same-city derby between Arsenal F.C. and Tottenham Hotspur F.C." };
  const plain = { ...fixture, id: "fixture-2", away: { id: "away-2", name: "Brentford", crest_url: null }, rivalry: null };
  const derbyFixture = { ...fixture, away: { id: "spurs", name: "Tottenham Hotspur", crest_url: null }, forecast: null, forecast_availability: "NOT_ENOUGH_HISTORY", rivalry: derby };
  beforeEach(() => {
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("/v1/competitions?") ? { competitions: [competition] }
        : url.includes("/v1/fixtures?") ? { date: "2026-09-29", groups: [{ competition, fixtures: [derbyFixture, plain] }] }
        : url.includes("/context") ? context : url.includes("/live") ? liveMatch : {};
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
  });
  // Unmount before removing the EventSource stub, so a pending subscription
  // cannot create the shared live-event manager disabled for later tests.
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("labels a derby without a forecast and explains it in the expanded detail", async () => {
    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    const badge = await screen.findByTitle("Derby: North London derby");
    expect(badge).toHaveTextContent("Derby");
    fireEvent.click(badge.closest("button")!);
    expect(await screen.findByText("North London derby")).toBeInTheDocument();
    expect(screen.getByText(/does not change the forecast/)).toBeInTheDocument();
  });

  it("hides or isolates rivalries locally and remembers the choice", async () => {
    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("Brentford");
    const fixtureRequests = () => vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/v1/fixtures?")).length;
    const before = fixtureRequests();
    fireEvent.change(screen.getByLabelText("Derbies & rivalries"), { target: { value: "exclude" } });
    await waitFor(() => expect(screen.queryByText("Tottenham Hotspur")).not.toBeInTheDocument());
    expect(screen.getByText("Brentford")).toBeInTheDocument();
    expect(window.localStorage.getItem("matchforge.rivalry-filter")).toBe("exclude");
    fireEvent.change(screen.getByLabelText("Derbies & rivalries"), { target: { value: "only" } });
    await waitFor(() => expect(screen.queryByText("Brentford")).not.toBeInTheDocument());
    expect(screen.getByText("Tottenham Hotspur")).toBeInTheDocument();
    expect(fixtureRequests()).toBe(before);
    fireEvent.click(screen.getByRole("button", { name: "Reset Filters" }));
    await screen.findByText("Brentford");
    expect(window.localStorage.getItem("matchforge.rivalry-filter")).toBeNull();
  });

  it("applies a remembered choice on the next visit", async () => {
    window.localStorage.setItem("matchforge.rivalry-filter", "exclude");
    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("Brentford");
    expect(screen.queryByText("Tottenham Hotspur")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Derbies & rivalries")).toHaveValue("exclude");
  });
});

describe("FixtureExplorer", () => {
  it.each([undefined, null, "UNKNOWN", "REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"])("preserves score basis %s without inferring it", (basis) => {
    const parsed = parseFixtureGroups({ groups: [{ competition, fixtures: [{ ...fixture, result_score_basis: basis }] }] });
    expect(parsed[0].fixtures[0].result_score_basis).toBe(basis ?? null);
  });

  beforeEach(() => {
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const responses = [
        ["/v1/competitions?", { competitions: [competition] }],
        ["/v1/fixtures?", { date: "2026-09-29", groups: [{ competition, fixtures: [fixture] }] }],
        ["/context", context], ["/live", liveMatch], ["/interpretation", interpretation], ["/forecasts/", forecast],
        ["external-predictions", { predictions: [] }],
      ] as const;
      const payload = responses.find(([path]) => url.includes(path))?.[1] ?? {};
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
  });
  // Unmount before removing the EventSource stub, so a pending subscription
  // cannot create the shared live-event manager disabled for later tests.
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("isolates failed context and live resources from a successful forecast", async () => {
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => /\/(context|live)$/.test(String(input))
      ? Promise.resolve(new Response(JSON.stringify({ error: "Resource unavailable" }), { status: 503 })) : original(input, options)));
    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Arsenal.*Chelsea/s })); });
    expect(screen.getByRole("alert")).toHaveTextContent("Resource unavailable");
    expect(screen.getByText("Forecast record")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Score matrix" }));
    expect(screen.getAllByText("14.0%")).toHaveLength(2);
    fireEvent.click(screen.getByRole("tab", { name: "Live Match" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Resource unavailable");
    expect(screen.queryByText("Loading live match")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Arsenal.*Chelsea/s })).toBeInTheDocument();
  });

  it("keeps an immutable forecast request stable and rejects its late superseded result", async () => {
    const original = fetch;
    let finish!: (value: Response) => void;
    let oldSignal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      if (String(input).endsWith("/forecasts/forecast-1")) {
        oldSignal = options?.signal ?? undefined;
        return new Promise<Response>((resolve) => { finish = resolve; });
      }
      if (String(input).endsWith("/forecasts/forecast-2")) return Promise.resolve(new Response(JSON.stringify({ ...forecast, id: "forecast-2", score_matrix: [{ home_goals: 2, away_goals: 0, probability: .21 }] })));
      return original(input, options);
    }));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    const view = render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    await waitFor(() => expect(oldSignal).toBeDefined());
    view.rerender(<ExpandedFixture fixture={{ ...group.fixtures[0], forecast: { ...group.fixtures[0].forecast! } }} competition={group.competition} />);
    expect(forecastRequests()).toBe(1);
    expect(oldSignal!.aborted).toBe(false);
    view.rerender(<ExpandedFixture fixture={{ ...group.fixtures[0], forecast: { ...group.fixtures[0].forecast!, id: "forecast-2" } }} competition={group.competition} />);
    expect(oldSignal!.aborted).toBe(true);
    fireEvent.click(screen.getByRole("tab", { name: "Score matrix" }));
    await waitFor(() => expect(screen.getAllByText("21.0%")).toHaveLength(2));
    await act(async () => finish(new Response(JSON.stringify(forecast))));
    expect(screen.getAllByText("21.0%")).toHaveLength(2);
    expect(screen.queryByText("14.0%")).not.toBeInTheDocument();
  });

  it("retains fixtures when a same-date reload fails, clears them with a loading state on date change, and recovers on retry", async () => {
    const original = fetch;
    let fail = false;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => fail && String(input).includes("/v1/fixtures?")
      ? Promise.resolve(new Response(JSON.stringify({ error: "Report unavailable" }), { status: 503 })) : original(input, options)));
    vi.useFakeTimers();
    try {
      render(<FixtureExplorer initialDate="2026-09-29" />);
      await vi.waitFor(() => expect(screen.getByText("Arsenal")).toBeInTheDocument());
      fail = true;
      // Live updates are off for this API, so the operator refreshes manually.
      fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
      await vi.waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Showing previously loaded fixtures"));
      expect(screen.getByText("Arsenal")).toBeInTheDocument();
      fail = false;
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await vi.waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
      fail = true;
      fireEvent.click(screen.getByRole("button", { name: "Next day" }));
      expect(screen.queryByText("Arsenal")).not.toBeInTheDocument();
      expect(screen.getByText("Loading fixtures for 2026-09-30…", { selector: ".resource-state" })).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(1000);
      await vi.waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Report unavailable"));
      expect(screen.queryByText("Arsenal")).not.toBeInTheDocument();
      fail = false;
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await vi.waitFor(() => expect(screen.getByText("Arsenal")).toBeInTheDocument());
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally { vi.useRealTimers(); }
  });

  it.each(["Unknown", "UNKNOWN"])("labels missing country %s clearly and filters it locally", async (country) => {
    const unknown = { ...competition, country, continent: "Unknown", type: "UNKNOWN" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("competitions")
        ? { competitions: [unknown] } : { groups: [{ competition: unknown, fixtures: [fixture] }] };
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    expect(await screen.findByRole("heading", { name: "Country unavailable — Premier League" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Country unavailable" })).toHaveValue(country);
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: country } });
    expect(screen.getByLabelText("Country")).toHaveValue(country);
    expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/fixtures?"))).toHaveLength(1);
  });

  it("keeps the last valid day when the date input is cleared", async () => {
    render(<FixtureExplorer initialDate="2026-09-29" />);
    await screen.findByRole("button", { name: /Arsenal.*Chelsea/s });
    fireEvent.change(screen.getByLabelText("Selected date"), { target: { value: "" } });
    expect(screen.getByRole("alert")).toHaveTextContent("Choose a valid fixture date");
    expect(screen.getByLabelText("Selected date")).toHaveValue("2026-09-29");
    fireEvent.click(screen.getByRole("button", { name: "Next day" }));
    expect(screen.getByLabelText("Selected date")).toHaveValue("2026-09-30");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.some(([input]) => /date=(&|$)/.test(String(input)))).toBe(false);
  });

  it("uses roving focus and complete tab-panel associations", async () => {
    render(<FixtureExplorer initialDate="2026-09-29" />);
    fireEvent.click(await screen.findByRole("button", { name: /Arsenal.*Chelsea/s }));
    const overview = screen.getByRole("tab", { name: "Overview" });
    overview.focus(); fireEvent.keyDown(overview, { key: "ArrowRight" });
    const markets = screen.getByRole("tab", { name: "Markets" });
    expect(markets).toHaveFocus(); expect(markets).toHaveAttribute("aria-selected", "true");
    expect(overview).toHaveAttribute("tabindex", "-1");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", markets.id);
    expect(markets.getAttribute("aria-controls")).toBe(screen.getByRole("tabpanel").id);
    fireEvent.keyDown(markets, { key: "Home" }); expect(screen.getByRole("tab", { name: "Live Match" })).toHaveFocus();
    fireEvent.keyDown(screen.getByRole("tab", { name: "Live Match" }), { key: "ArrowLeft" });
    expect(screen.getByRole("tab", { name: "Forecast history" })).toHaveFocus();
  });

  it("renders the dense fixture list and expands the match inline", async () => {
    render(<FixtureExplorer initialDate="2026-09-29" />);
    const row = await screen.findByRole("button", { name: /Arsenal.*Chelsea/s });
    expect(screen.getByRole("heading", { name: "England — Premier League" })).toBeInTheDocument();
    expect(row).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(row);
    expect(row).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByRole("tab", { name: "Score matrix" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Forecast record")).toBeInTheDocument());
    expect(await screen.findByRole("heading", { name: "What MatchForge expects" })).toBeInTheDocument();
    // Statements come from the backend record with team names substituted, never computed here.
    expect(screen.getByText("The most likely single result is a win for Arsenal at 62.0%. That is more than half of the forecast's probability.")).toBeInTheDocument();
    expect(screen.queryByText(/\{home\}|\{away\}/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Score matrix" }));
    expect(screen.getByText("0–3 goals · fixed intensity scale: 0–20%")).toBeInTheDocument();
  });

  it.each(["legacy", "v2"])("renders %s aggregated tail buckets without claiming an exact score", async (representation) => {
    const cell = representation === "legacy"
      ? { home_goals: 5, away_goals: 5, probability: .7 }
      : { home_goals: 5, away_goals: 5, probability: .7, home_label: "5+", away_label: "5+", home_bucket_kind: "AT_LEAST", away_bucket_kind: "AT_LEAST" };
    const exactCells = representation === "legacy" ? forecast.score_matrix : forecast.score_matrix.map((score) => ({ ...score, home_label: String(score.home_goals), away_label: String(score.away_goals), home_bucket_kind: "EXACT", away_bucket_kind: "EXACT" }));
    const tailForecast = { ...forecast, ...(representation === "v2" ? { score_matrix_version: "compact-buckets-v2" } : {}), score_matrix: [...exactCells, cell] };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("/v1/competitions?") ? { competitions: [competition] }
        : url.includes("/v1/fixtures?") ? { groups: [{ competition, fixtures: [fixture] }] }
        : url.includes("/context") ? context : url.includes("/interpretation") ? { ...interpretation, status: "PENDING", interpretation: null } : tailForecast;
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    fireEvent.click(await screen.findByRole("button", { name: /Arsenal.*Chelsea/s }));
    await waitFor(() => expect(screen.getByText("Aggregate score category")).toBeInTheDocument());
    expect(screen.getAllByText("5+–5+")[0].closest("div")).toHaveTextContent("70.0%");
    expect(screen.getByText("Interpretation not ready")).toBeInTheDocument();
    expect(screen.queryByText("5–5")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Score matrix" }));
    expect(screen.getByText("5+–5+")).toBeInTheDocument();
    expect(screen.queryByText("5–5")).not.toBeInTheDocument();
  });

  it("rejects contradictory score-bucket metadata and unknown legacy interpretation", () => {
    expect(() => parseForecast({ ...forecast, score_matrix_version: "compact-buckets-v2", score_matrix: [{ home_goals: 5, away_goals: 5, probability: .1, home_label: "5", away_label: "5+", home_bucket_kind: "AT_LEAST", away_bucket_kind: "AT_LEAST" }] })).toThrow("home_label");
    expect(() => parseForecast({ ...forecast, model_algorithm_version: "unknown-model" })).toThrow("score_matrix_version");
  });

  it("keeps unavailable fixtures visible without invented probabilities", async () => {
    const unavailable = { ...fixture, id: "fixture-2", forecast: null, forecast_availability: "NOT_ENOUGH_HISTORY" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("competitions") ? { competitions: [competition] } : { groups: [{ competition, fixtures: [unavailable] }] };
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    expect(await screen.findByText("Not enough history", { selector: ".availability" })).toBeInTheDocument();
    expect(screen.getByText("Arsenal")).toBeInTheDocument();
  });

  it("shows recent form for fixtures without a forecast", async () => {
    const unavailable = { ...fixture, id: "fixture-no-forecast", forecast: null, forecast_availability: "NOT_ENOUGH_HISTORY" };
    const availableContext = {
      ...context,
      fixture_id: unavailable.id,
      home_form: [{ kickoff_at: "2026-09-20T15:00:00Z", opponent: "Liverpool", venue: "HOME", goals_for: 2, goals_against: 0, result: "W" }],
      away_form: [{ kickoff_at: "2026-09-20T15:00:00Z", opponent: "Manchester City", venue: "AWAY", goals_for: 1, goals_against: 1, result: "D" }],
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(String(input).includes("/context") ? availableContext : liveMatch), { status: 200 })));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [unavailable] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    expect(await screen.findByRole("heading", { name: "Recent form" })).toBeInTheDocument();
    expect(screen.getByText("2–0")).toBeInTheDocument();
    expect(screen.getByText("1–1")).toBeInTheDocument();
    expect(screen.getAllByText("Not enough qualified match history")).toHaveLength(2);
  });

  it("labels form order, marks awarded results and lists selected matches", async () => {
    const window = { basis: "OFFICIAL", scope: "ALL_COMPETITIONS", venue: "ALL", requested: 5, actual: 2, coverage: "PARTIAL", flags: ["AWARDED_INCLUDED", "STALE"], results: "LW", fixture_ids: ["a", "p"], oldest_kickoff_at: "2026-01-20T15:00:00Z", fingerprint: "a".repeat(64) };
    const team = { team_id: "t", windows: { OFFICIAL_ALL_5: window }, pending_fixture_ids: [] };
    const formContext = {
      ...context,
      home_form: [
        { kickoff_at: "2026-09-20T15:00:00Z", opponent: "Liverpool", venue: "AWAY", goals_for: 0, goals_against: 3, result: "L", fixture_id: "a", result_class: "AWARDED", score_basis: "UNKNOWN", competition_scope: "LEAGUE", verification: "CANONICAL_RESULT" },
        { kickoff_at: "2026-01-20T15:00:00Z", opponent: "Everton", venue: "HOME", goals_for: 2, goals_against: 1, result: "W", fixture_id: "p", result_class: "PLAYED", score_basis: "REGULATION_90", competition_scope: "LEAGUE", verification: "QUALIFIED_HISTORY" },
      ],
      form: { policy_version: "form-policy-v1", order: "NEWEST_FIRST", default_window: "OFFICIAL_ALL_5", home: team, away: { ...team, windows: {} } },
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(String(input).includes("/context") ? formContext : liveMatch), { status: 200 })));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    expect(await screen.findByText("Last 5 official results · newest first →")).toBeInTheDocument();
    const awardedTile = screen.getByLabelText("L 3–0 (A) at Liverpool, 2026-09-20, awarded");
    expect(awardedTile).toHaveTextContent("3–0*");
    expect(awardedTile).toHaveAttribute("data-venue", "A");
    expect(screen.getByText(/Form notes \(3\)/)).toBeInTheDocument();
    expect(screen.getByText("Only 2 of 5 results available")).toBeInTheDocument();
    expect(screen.getByText("Oldest match is more than 180 days before kickoff")).toBeInTheDocument();
    fireEvent.click(awardedTile);
    expect(screen.getByText(/Canonical result \(not yet qualified history\)/)).toBeInTheDocument();
  });

  it("reloads context only when a committed change names it, never its immutable forecast", async () => {
    vi.useFakeTimers();
    let contextRequests = 0;
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      if (String(input).endsWith("/context")) {
        contextRequests++;
        return Promise.resolve(new Response(JSON.stringify({ ...context,
          home_form: contextRequests < 2 ? [] : [{ kickoff_at: "2026-09-20T15:00:00Z", opponent: "Liverpool", venue: "HOME", goals_for: 2, goals_against: 0, result: "W" }],
        })));
      }
      return original(input, options);
    }));
    try {
      const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
      const view = render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
      await act(async () => { await Promise.resolve(); });
      expect(contextRequests).toBe(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000); });
      expect(contextRequests).toBe(1);
      view.rerender(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} changes={{ live: 1 }} />);
      await act(async () => { await Promise.resolve(); });
      expect(contextRequests).toBe(1);
      view.rerender(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} changes={{ live: 1, context: 1 }} />);
      await act(async () => { await Promise.resolve(); });
      expect(contextRequests).toBe(2);
      expect(screen.getByText("2–0")).toBeInTheDocument();
      expect(forecastRequests()).toBe(1);
      view.unmount();
    } finally { vi.useRealTimers(); }
  });

  it("backs off and bounds repeated report misses after a context change", async () => {
    vi.useFakeTimers();
    let calls = 0;
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      if (!String(input).endsWith("/context")) return original(input, options);
      calls++;
      return Promise.resolve(new Response(JSON.stringify(calls === 1 ? context : { error: "Report pending" }), { status: calls === 1 ? 200 : 503 }));
    }));
    try {
      const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
      const view = render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
      await act(async () => { await Promise.resolve(); });
      view.rerender(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} changes={{ context: 1 }} />);
      await act(async () => { await Promise.resolve(); });
      expect(calls).toBe(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(calls).toBe(3);
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(calls).toBe(3);
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(calls).toBe(4);
      // Retries for a missing report are bounded; they never become polling.
      for (let step = 0; step < 60; step++) await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
      expect(calls).toBe(7);
      view.unmount();
    } finally { vi.useRealTimers(); }
  });

  it("keeps competition selection in the toolbar and clears it when geography changes", async () => {
    const other = { ...competition, id: "league-2", name: "Serie A", country: "Italy" };
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).includes("/competitions?")
      ? Promise.resolve(new Response(JSON.stringify({ competitions: [competition, other] }))) : original(input, options)));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    await screen.findByRole("option", { name: "England" });
    fireEvent.change(screen.getByLabelText("Competition"), { target: { value: "league-1" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "Italy" } });
    expect(screen.getByLabelText("Competition")).toHaveValue("");
    expect(screen.queryByRole("option", { name: "Premier League" })).not.toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Competition coverage" })).not.toBeInTheDocument();
    expect(screen.getByText("No fixtures found")).toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/fixtures?"))).toHaveLength(1);
  });

  it("retries context after a temporary report miss", async () => {
    vi.useFakeTimers();
    let contextRequests = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/context") && ++contextRequests === 1) return new Response(JSON.stringify({ error: "Resource unavailable" }), { status: 503 });
      return new Response(JSON.stringify(String(input).includes("/context") ? context : liveMatch), { status: 200 });
    }));
    try {
      const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
      render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(screen.getAllByText("Recent form is refreshing")).toHaveLength(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(contextRequests).toBe(2);
      expect(screen.getAllByText("No qualified match history")).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["SOURCE_NOT_COVERED", "AWAITING_PROVIDER_UPDATE", "SOURCE_FRESHNESS_UNKNOWN", "SOMETHING_NEW"])("shows FRO in the row and live tab when a live score is missing (%s)", async (availability) => {
    const missing = { ...fixture, status: "LIVE", lifecycle_state: "LIVE", score_availability: availability };
    const live = { ...liveMatch, status: "LIVE", home_score: null, away_score: null, score_source: null, availability: { ...liveMatch.availability, score: false } };
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      if (url.includes("/fixtures?")) return new Response(JSON.stringify({ groups: [{ competition, fixtures: [missing] }] }));
      if (url.endsWith("/live")) return new Response(JSON.stringify(live));
      return original(input, options);
    }));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    const row = await screen.findByRole("button", { name: /Arsenal.*Chelsea.*Final result only/s });
    expect(screen.getByText("FRO", { selector: ".score abbr" })).toHaveAttribute("title", "Final result only");
    fireEvent.click(row);
    fireEvent.click(await screen.findByRole("tab", { name: "Live Match" }));
    expect(await screen.findByText("FRO", { selector: ".live-score abbr" })).toHaveAttribute("title", "Final result only");
  });

  it("classifies live, missing-score, overdue, finished and recovered fixtures by the served lifecycle", async () => {
    const live = { ...fixture, id: "fx-live", status: "LIVE", home_score: 2, away_score: 1, match_minute: 30, lifecycle_state: "LIVE", score_availability: "AVAILABLE" };
    const missing = { ...fixture, id: "fx-missing", status: "HALF_TIME", home_score: null, away_score: null, lifecycle_state: "LIVE", score_availability: "AWAITING_PROVIDER_UPDATE" };
    // A score diagnosis beside an overdue lifecycle is ignored: the lifecycle explains the missing result.
    const overdue = { ...fixture, id: "fx-overdue", status: "LIVE", home_score: null, away_score: null, lifecycle_state: "RECOVERY_IN_PROGRESS", score_availability: "SOURCE_NOT_COVERED" };
    const finished = { ...fixture, id: "fx-finished", status: "FINISHED", home_score: 3, away_score: 0, lifecycle_state: "FINISHED" };
    const recovered = { ...fixture, id: "fx-recovered", kickoff_at: "2026-09-28T15:00:00Z", status: "FINISHED", home_score: 4, away_score: 4, lifecycle_state: "FINISHED" };
    const fixtures = [live, missing, overdue, finished, recovered];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(String(input).includes("/fixtures?") ? { groups: [{ competition, fixtures }] } : liveMatch), { status: 200 })));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    expect(await screen.findByText("2–1")).toBeInTheDocument();
    expect(screen.getByText("FRO")).toBeInTheDocument();
    expect(screen.getByText("Checking final")).toBeInTheDocument();
    expect(screen.getByText("3–0")).toBeInTheDocument();
    expect(screen.getByText("4–4")).toBeInTheDocument();
    expect(screen.getAllByText("LIVE", { selector: ".live-indicator" })).toHaveLength(2);
    for (const [name, count] of [["All", 5], ["Upcoming", 0], ["Live", 2], ["Awaiting result", 1], ["Finished", 2], ["Not played", 0]] as const) {
      expect(screen.getByRole("button", { name: `${name} ${count}` })).toBeInTheDocument();
    }
  });

  it("marks a fixture whose result is overdue instead of showing it as upcoming", async () => {
    const overdue = { ...fixture, lifecycle_state: "RECOVERY_BLOCKED", recovery_blocker: "PROVIDER_RESTRICTED" };
    const stuck = { ...fixture, id: "fixture-2", status: "LIVE", home_score: 1, away_score: 0, lifecycle_state: "RECOVERY_IN_PROGRESS", last_successful_update: "2026-09-29T16:30:00Z" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(String(input).includes("/fixtures?") ? { groups: [{ competition, fixtures: [overdue, stuck] }] } : liveMatch), { status: 200 })));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    expect(await screen.findByText("Result unavailable")).toBeInTheDocument();
    expect(screen.queryByText(/provider window closed/)).not.toBeInTheDocument();
    expect(screen.getByText("Checking final")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upcoming 0" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Live 0" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Awaiting result 2" })).toBeInTheDocument();
    // A stored LIVE status long after kickoff is neither live nor a result.
    expect(screen.queryByText("LIVE", { selector: ".live-indicator" })).not.toBeInTheDocument();
    expect(screen.getByText("1–0")).toBeInTheDocument();
    expect(screen.getByText(/Last verified at/)).toBeInTheDocument();
    expect(screen.queryByText(/update delayed/)).not.toBeInTheDocument();
  });

  it("distinguishes unknown freshness and unresolved lifecycle from timed incidents", async () => {
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).endsWith("/live")
      ? Promise.resolve(new Response(JSON.stringify({ ...liveMatch, status: "SCHEDULED", home_score: null, away_score: null, score_source: null, partial: true }), { status: 200 }))
      : original(input, options)));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    // Live freshness is not a warning for a fixture that is not in play.
    await screen.findByRole("button", { name: /Arsenal.*Chelsea/s });
    expect(screen.queryByText("Freshness unknown")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Arsenal.*Chelsea/s }));
    fireEvent.click(await screen.findByRole("tab", { name: "Live Match" }));
    expect(await screen.findByText(/Match status unresolved: timed incidents/)).toBeInTheDocument();
    expect(screen.getByText("Score unavailable")).toBeInTheDocument();
    expect(screen.getAllByText(/pitchapi · fetch freshness unknown/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/pitchapi · fetch fresh ·/)).not.toBeInTheDocument();
  });

  it("shows freshness only for matches in play, never for finished ones", async () => {
    const kickoff = new Date(Date.now() - 50 * 60_000).toISOString();
    const inPlay = { ...fixture, id: "in-play", kickoff_at: kickoff, status: "HALF_TIME", lifecycle_state: "LIVE", home_score: 0, away_score: 1, freshness: "UNKNOWN", stale: false };
    const finished = { ...fixture, id: "finished", status: "FINISHED", lifecycle_state: "FINISHED", home_score: 3, away_score: 0, freshness: "STALE", stale: true, home: { id: "h2", name: "Leeds", crest_url: null }, away: { id: "a2", name: "Fulham", crest_url: null } };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("competitions")
        ? { competitions: [competition] }
        : { groups: [{ competition, fixtures: [inPlay, finished] }] };
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    render(<FixtureExplorer initialDate={kickoff.slice(0, 10)} />);
    expect(await screen.findByText("HT")).toBeInTheDocument();
    expect(screen.getAllByText("Checking score")).toHaveLength(1);
    expect(screen.getByText("FT")).toBeInTheDocument();
    expect(screen.queryByText(/update delayed/)).not.toBeInTheDocument();
  });

  it("renders live score, clock, delayed state, and live-only filter", async () => {
    const live = {
      ...fixture,
      status: "LIVE",
      home_score: 2,
      away_score: 1,
      provider: "pitchapi",
      provider_status: "live",
      match_minute: 72,
      added_time: 2,
      period: "second_half",
      last_successful_update: "2026-09-29T16:30:00Z",
      stale: true,
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("competitions")
        ? { competitions: [competition] }
        : { groups: [{ competition, fixtures: [live] }] };
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));

    render(<FixtureExplorer initialDate="2026-09-29" />);

    expect(await screen.findByText("LIVE", { selector: ".live-indicator" })).toBeInTheDocument();
    expect(screen.getByText("72+2′ · update delayed")).toBeInTheDocument();
    expect(screen.getByText("2–1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Live 1/ }));
    expect(screen.getByText("Arsenal")).toBeInTheDocument();
  });

  it("shows suspended state and score without treating it as actively live", async () => {
    const suspended = {
      ...fixture,
      status: "SUSPENDED",
      home_score: 1,
      away_score: 1,
      provider: "fotmob",
      provider_status: "SUSP",
      match_minute: null,
      added_time: null,
      period: null,
      last_successful_update: "2026-09-29T16:30:00Z",
      stale: false,
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("competitions")
        ? { competitions: [competition] }
        : { groups: [{ competition, fixtures: [suspended] }] };
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));

    render(<FixtureExplorer initialDate="2026-09-29" />);

    expect(await screen.findByText("SUSPENDED")).toBeInTheDocument();
    expect(screen.getByText("1–1")).toBeInTheDocument();
    expect(screen.queryByText("LIVE", { selector: ".live-indicator" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Live 0/ })).toBeInTheDocument();
  });

  it("keeps the published market view while the interpretation is pending", async () => {
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).endsWith("/interpretation")
      ? Promise.resolve(new Response(JSON.stringify({ ...interpretation, status: "PENDING", interpretation: null }))) : original(input, options)));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    fireEvent.click(screen.getByRole("tab", { name: "Markets" }));
    expect(await screen.findByText("Interpretation not ready")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(await screen.findByText("51.0%")).toBeInTheDocument();
    expect(screen.getByText("55.0%")).toBeInTheDocument();
    expect(screen.getByText("33.0%")).toBeInTheDocument();
    expect(screen.getByText("22.0%")).toBeInTheDocument();
  });

  it("shows the market explorer for the same forecast revision", async () => {
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    fireEvent.click(screen.getByRole("tab", { name: "Markets" }));
    expect(await screen.findByRole("heading", { name: "Most probable supported outcomes" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Double chance" })).toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).endsWith("/fixtures/fixture-1/forecasts/forecast-1/interpretation"))).toBe(true);
  });

  it("orders incidents by time and added time, preserves tied provider order and keeps unknown times last", async () => {
    const original = fetch;
    const events = [
      { ...liveMatch.events[0], id: "z", minute: null, added_time: null, player_name: "Unknown" },
      { ...liveMatch.events[0], id: "added", added_time: 2, player_name: "Added" },
      { ...liveMatch.events[0], id: "b", player_name: "Tie" },
      { ...liveMatch.events[0], id: "a", player_name: "Later" },
      { ...liveMatch.events[0], id: "early", minute: 3, player_name: "Early" },
    ];
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).endsWith("/live")
      ? Promise.resolve(new Response(JSON.stringify({ ...liveMatch, events }))) : original(input, options)));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    fireEvent.click(screen.getByRole("tab", { name: "Live Match" }));
    await screen.findByText("Early");
    const names = [...document.querySelectorAll(".incident-list li > span")].map((node) => node.textContent);
    expect(names).toEqual(["Early", "Tie", "Later", "Added", "Unknown"]);
  });

  it("shows unresolved score disagreement and separate football ordering evidence", async () => {
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).endsWith("/live")
      ? Promise.resolve(new Response(JSON.stringify({ ...liveMatch, score_conflict: true, partial: true,
        score_source: { ...liveMatch.score_source, ordering_basis: "MATCH_CLOCK" } }))) : original(input, options)));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    fireEvent.click(screen.getByRole("tab", { name: "Live Match" }));
    expect(await screen.findByText(/Retained provider scores disagree/)).toBeInTheDocument();
    expect(screen.getByText(/match clock available/)).toBeInTheDocument();
    expect(screen.getAllByText(/football update order unknown/)).toHaveLength(2);
    expect(document.querySelector(".live-score b")).toHaveTextContent("2–1");
  });

  it("explains withheld resources when native fixture identity conflicts", async () => {
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).endsWith("/live")
      ? Promise.resolve(new Response(JSON.stringify({ ...liveMatch, events: [], statistics: [], partial: true, resource_identity_conflict: true }))) : original(input, options)));
    const group = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture] }] })[0];
    render(<ExpandedFixture fixture={group.fixtures[0]} competition={group.competition} />);
    fireEvent.click(screen.getByRole("tab", { name: "Live Match" }));
    expect(await screen.findByText(/incidents or statistics are withheld/)).toBeInTheDocument();
  });

  it("renders confirmed live 0-0, compact scorers, and provider statistics", async () => {
    const live = { ...fixture, status: "LIVE", home_score: 0, away_score: 0, goal_scorers: liveMatch.events };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("competitions") ? { competitions: [competition] }
        : url.includes("/live") ? { ...liveMatch, status: "LIVE", home_score: 0, away_score: 0, match_minute: 14 }
        : { groups: [{ competition, fixtures: [live] }] };
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    expect(await screen.findByText("0–0")).toBeInTheDocument();
    expect(screen.getByText("Saka 14′")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Arsenal.*Chelsea/s }));
    expect(await screen.findByRole("heading", { name: "Current match statistics" })).toBeInTheDocument();
    expect(screen.getByText("Ball possession")).toBeInTheDocument();
    expect(screen.getByText("55%", { selector: ".live-stat b" })).toBeInTheDocument();
  });

  it("sends the selected display timezone and skips safety polling for inactive historical fixtures", async () => {
    vi.useFakeTimers();
    try {
      render(<FixtureExplorer initialDate="2026-09-29" />);
      await vi.waitFor(() => expect(screen.getByText("Arsenal")).toBeInTheDocument());
      const fixtureCalls = () => vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/v1/fixtures?")).length;
      expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).includes("timezone=Africa%2FLagos"))).toBe(true);
      const before = fixtureCalls();
      await act(async () => { await vi.advanceTimersByTimeAsync(30 * 60_000); });
      expect(fixtureCalls()).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["Europa League", "2026-10-15"],
    ["Conference League", "2026-10-15"],
    ["Botola Pro", "2026-10-14"],
  ])("replaces %s representatives from committed changes and across date navigation", async (name, date) => {
    const league = { ...competition, name };
    let current = { ...fixture, id: "provisional", version: 1, forecast: null, home_score: null as number | null, away_score: null as number | null };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(
      String(input).includes("/competitions?") ? { competitions: [league] }
        : { checkpoint: `v1;fixtures:${new URL(String(input)).searchParams.get("date")}=${current.version === 1 ? 1 : 3}`, groups: [{ competition: league, fixtures: [current, { ...fixture, id: "separate-cup-leg", version: 1 }] }] },
    ))));
    vi.useFakeTimers();
    try {
      let view!: ReturnType<typeof render>;
      await act(async () => { view = render(<FixtureExplorer initialDate={date} />); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(screen.getAllByRole("button", { name: /Arsenal.*Chelsea/s })).toHaveLength(2);
      current = { ...current, id: "admitted-representative", version: 2, status: "LIVE", home_score: 1, away_score: 0 };
      for (const [offset, id] of [[2, "provisional"], [3, "admitted-representative"]] as const) {
        FakeEventSource.latest().emit("change", committedChange(`fixtures:${date}`, offset, { entity_id: id, version: 2, changes: ["identity"], invalidates: ["fixture"] }));
      }
      await act(async () => { await vi.advanceTimersByTimeAsync(300); });
      expect(screen.getByText("1–0")).toBeInTheDocument();
      view.rerender(<FixtureExplorer initialDate={date} />);
      expect(screen.getAllByRole("button", { name: /Arsenal.*Chelsea/s })).toHaveLength(2);
      expect(screen.getAllByRole("heading", { name: `England — ${name}` })).toHaveLength(1);
      expect(screen.getByRole("button", { name: "All 2" })).toBeInTheDocument();
      expect(document.querySelector('[data-fixture-id="provisional"]')).toBeNull();
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next day" })); });
      expect(screen.getAllByRole("button", { name: /Arsenal.*Chelsea/s })).toHaveLength(2);
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Previous day" })); });
      expect(screen.getAllByRole("button", { name: /Arsenal.*Chelsea/s })).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("filters published predictions and actual results independently with exact immediate thresholds", async () => {
    const items = [
      { ...fixture, id: "won", status: "FINISHED", result_score_basis: "REGULATION_90", home_score: 2, away_score: 0, forecast: { ...fixture.forecast, probabilities: { home: .55, draw: .25, away: .2 } } },
      { ...fixture, id: "lost", status: "FINISHED", result_score_basis: "REGULATION_90", home_score: 0, away_score: 1, forecast: { ...fixture.forecast, probabilities: { home: .58, draw: .22, away: .2 } } },
      { ...fixture, id: "draw", status: "FINISHED", result_score_basis: "REGULATION_90", home_score: 0, away_score: 0, forecast: { ...fixture.forecast, probabilities: { home: .2, draw: .58, away: .22 } } },
      { ...fixture, id: "missing", status: "FINISHED", result_score_basis: "REGULATION_90", home_score: 2, away_score: 0, forecast: null, forecast_availability: "NOT_ENOUGH_HISTORY" },
      { ...fixture, id: "scheduled" },
    ];
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => String(input).includes("/fixtures?")
      ? Promise.resolve(new Response(JSON.stringify({ groups: [{ competition, fixtures: items }] }))) : original(input, options)));
    render(<FixtureExplorer initialDate="2026-09-29" />);
    await screen.findByText("5 matching fixtures of 5");
    const requests = vi.mocked(fetch).mock.calls.length;
    fireEvent.change(screen.getByLabelText("Predicted outcome"), { target: { value: "home" } });
    fireEvent.click(screen.getByRole("button", { name: "55%" }));
    expect(screen.getByText("2 matching fixtures of 5")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Actual match result"), { target: { value: "HOME_WON" } });
    expect(screen.getByText("1 matching fixture of 5")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Minimum predicted probability (%)"), { target: { value: "58" } });
    expect(screen.getByText("No fixtures found")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Actual match result"), { target: { value: "AWAY_WON" } });
    expect(screen.getByText("1 matching fixture of 5")).toBeInTheDocument();
    expect(screen.getByRole("slider")).toHaveAttribute("aria-valuenow", "58");
    fireEvent.keyDown(screen.getByRole("slider"), { key: "ArrowRight" });
    expect(screen.getByLabelText("Minimum predicted probability (%)")).toHaveValue(59);
    fireEvent.change(screen.getByLabelText("Predicted outcome"), { target: { value: "draw" } });
    fireEvent.change(screen.getByLabelText("Actual match result"), { target: { value: "DRAW" } });
    fireEvent.change(screen.getByLabelText("Minimum predicted probability (%)"), { target: { value: "58" } });
    expect(screen.getByText("1 matching fixture of 5")).toBeInTheDocument();
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(requests);
    fireEvent.click(screen.getByRole("button", { name: "Reset Filters" }));
    expect(screen.getByText("5 matching fixtures of 5")).toBeInTheDocument();
    expect(screen.getByLabelText("Predicted outcome")).toHaveValue("either");
    expect(screen.getByLabelText("Actual match result")).toHaveValue("ALL");
    expect(screen.getByLabelText("Minimum predicted probability (%)")).toHaveValue(null);
    fireEvent.change(screen.getByLabelText("Minimum predicted probability (%)"), { target: { value: "0" } });
    expect(screen.getByText("4 matching fixtures of 5")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Minimum predicted probability (%)"), { target: { value: "" } });
    expect(screen.getByText("5 matching fixtures of 5")).toBeInTheDocument();
  });

  it("resets geography, team, status, availability, rivalry and probability while preserving the selected matchday", async () => {
    render(<FixtureExplorer initialDate="2026-12-08" />);
    await screen.findByText("1 matching fixture of 1");
    for (const targetDate of ["2026-12-05", "2026-12-08", "2026-12-12"]) {
      fireEvent.change(screen.getByLabelText("Selected date"), { target: { value: targetDate } });
      await screen.findByText("1 matching fixture of 1");
      const fixtureRequestsBefore = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/v1/fixtures?")).length;
      fireEvent.change(screen.getByLabelText("Continent"), { target: { value: "Europe" } });
      fireEvent.change(screen.getByLabelText("Country"), { target: { value: "England" } });
      fireEvent.change(screen.getByLabelText("Competition"), { target: { value: "league-1" } });
      fireEvent.change(screen.getByLabelText("Team"), { target: { value: "missing" } });
      fireEvent.change(screen.getByLabelText("Forecast"), { target: { value: "NOT_ENOUGH_HISTORY" } });
      fireEvent.change(screen.getByLabelText("Derbies & rivalries"), { target: { value: "only" } });
      fireEvent.click(screen.getByRole("button", { name: /^Awaiting result/ }));
      fireEvent.click(screen.getByRole("button", { name: "100%" }));
      expect(screen.getByText("0 matching fixtures of 1")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Reset Filters" }));
      fireEvent.click(screen.getByRole("button", { name: "Reset Filters" }));
      await screen.findByText("1 matching fixture of 1");
      expect(screen.getByLabelText("Selected date")).toHaveValue(targetDate);
      for (const label of ["Continent", "Country", "Competition", "Team", "Forecast", "Derbies & rivalries"]) {
        expect(screen.getByLabelText(label)).toHaveValue("");
      }
      expect(screen.getByRole("button", { name: /^All / })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByRole("button", { name: "Any" })).toHaveAttribute("aria-pressed", "true");
      const fixtureRequestsAfter = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/v1/fixtures?")).length;
      expect(fixtureRequestsAfter).toBe(fixtureRequestsBefore);
    }
  });

  it("executes Resolve Duplicates and Correct Fixture Dates in one click without credential prompts", async () => {
    const original = fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/api/duplicate-resolution")) {
        return Promise.resolve(new Response(JSON.stringify({
          run_id: "dup-1", status: "SUCCEEDED", date: "2026-09-29", timezone: "Africa/Lagos", reused: false,
          result: {
            status: "COMPLETED", resolved: 1, outcomes: { RESOLVED: 1 }, kickoff_corrections: [],
            aliases: [], remaining: [], dismissed: [], dispositions: { RESOLVED: 1 },
            team_identity: { merged: 0 }, unexamined_clusters: 0, cluster_errors: [],
            duration_ms: 500, affected_dates: ["2026-09-29"],
          },
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      if (url.endsWith("/admin/api/fixture-date-correction")) {
        return Promise.resolve(new Response(JSON.stringify({
          run_id: "date-1", status: "SUCCEEDED", date: "2026-09-29", timezone: "Africa/Lagos", reused: false,
          result: {
            status: "COMPLETED", fixtures_examined: 5, incorrectly_dated_identified: 1,
            relocated: 1, duplicates_consolidated: 0, missing_results_recovered: 1,
            statuses_corrected: 1, confirmed_correct: 4, awaiting_evidence: 0,
            owner_intervention_required: 0, duration_ms: 820,
            relocations: [{
              fixture_id: "fixture-1", home: "Arsenal", away: "Chelsea", competition: "Premier League",
              old_kickoff_at: "2026-09-29T15:00:00Z", new_kickoff_at: "2026-09-30T19:45:00Z",
              old_matchday: "2026-09-29", new_matchday: "2026-09-30", authority: "SOCCERWAY", action: "RELOCATED",
            }],
            unresolved_cases: [], affected_dates: ["2026-09-29", "2026-09-30"],
            provider_errors: {}, errors: [],
          },
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      return original(input, options);
    }));
    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("1 matching fixture of 1");

    const beforeFixtures = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/v1/fixtures?")).length;
    fireEvent.click(screen.getByTestId("resolve-duplicates"));
    await waitFor(() => expect(screen.getByTestId("duplicate-resolution-status")).toHaveTextContent(/1 conflict resolved/));
    expect(screen.queryByText(/Unlock owner actions/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("correct-fixture-dates"));
    await waitFor(() => expect(screen.getByTestId("fixture-date-correction-status")).toHaveTextContent(/5 examined · 1 wrong-day identified · 1 relocated/));
    expect(screen.getByTestId("fixture-date-correction-status")).toHaveTextContent(/2026-09-29.*2026-09-30/);
    expect(screen.queryByText(/Unlock owner actions/i)).not.toBeInTheDocument();

    const afterFixtures = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/v1/fixtures?")).length;
    expect(afterFixtures).toBeGreaterThan(beforeFixtures);
  });

  it("renders three icon-only integrity buttons per competition heading and scopes requests with dismissible feedback", async () => {
    window.localStorage?.clear?.();
    window.sessionStorage?.clear?.();
    const original = fetch;
    let resolvePendingScore: ((res: Response) => void) | null = null;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      if (url.includes("/v1/fixtures?")) {
        return Promise.resolve(new Response(JSON.stringify({
          date: "2026-09-29",
          groups: [{
            competition: { id: "comp-1", name: "Premier League", country: "England", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false }, availability_status: "FORECAST_AVAILABLE", sources: {} },
            fixtures: [{
              id: "awaiting-1", kickoff_at: "2026-09-29T10:00:00Z", status: "SCHEDULED", lifecycle_state: "AWAITING_RESULT",
              result_score_basis: "UNKNOWN", home: { id: "h", name: "Arsenal", crest_url: null }, away: { id: "a", name: "Chelsea", crest_url: null },
              home_score: null, away_score: null, venue: null, round: null, forecast_availability: "FORECAST_AVAILABLE",
              forecast: { id: "f", expected_home_goals: 1.5, expected_away_goals: 1, probabilities: { home: 0.55, draw: 0.35, away: 0.1 } },
            }],
          }],
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      if (url.endsWith("/v1/score-refresh")) {
        const body = JSON.parse(String(options?.body ?? "{}"));
        if (body.competition_id) {
          return new Promise<Response>((resolve) => {
            resolvePendingScore = resolve;
          });
        }
      }
      if (url.endsWith("/admin/api/duplicate-resolution")) {
        const body = JSON.parse(String(options?.body ?? "{}"));
        return Promise.resolve(new Response(JSON.stringify({
          run_id: "comp-dup-1", status: "SUCCEEDED", date: "2026-09-29", timezone: "Africa/Lagos",
          competition_id: body.competition_id, reused: false,
          result: {
            status: "COMPLETED", resolved: 2, outcomes: { RESOLVED: 2 }, kickoff_corrections: [],
            aliases: [], remaining: [], dismissed: [], dispositions: { RESOLVED: 2 },
            team_identity: { merged: 0 }, unexamined_clusters: 0, cluster_errors: [],
            duration_ms: 120, affected_dates: ["2026-09-29"],
          },
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      if (url.endsWith("/admin/api/fixture-date-correction")) {
        const body = JSON.parse(String(options?.body ?? "{}"));
        return Promise.resolve(new Response(JSON.stringify({
          run_id: "comp-date-1", status: "SUCCEEDED", date: "2026-09-29", timezone: "Africa/Lagos",
          competition_id: body.competition_id, reused: false,
          result: {
            status: "COMPLETED", fixtures_examined: 2, incorrectly_dated_identified: 0,
            relocated: 0, duplicates_consolidated: 0, missing_results_recovered: 0,
            statuses_corrected: 0, confirmed_correct: 2, awaiting_evidence: 0,
            owner_intervention_required: 0, duration_ms: 95,
            relocations: [], unresolved_cases: [], affected_dates: ["2026-09-29"],
            provider_errors: {}, errors: [],
          },
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      return original(input, options);
    }));

    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("1 matching fixture of 1");

    const scoresBtn = screen.getByTestId("competition-refresh-scores");
    const dupBtn = screen.getByTestId("competition-resolve-duplicates");
    const dateBtn = screen.getByTestId("competition-correct-dates");

    // Each competition button names its competition; the toolbar names its all-competition scope.
    expect(scoresBtn).toHaveAttribute("aria-label", "Refresh Premier League scores");
    expect(scoresBtn).toHaveAttribute("data-tooltip", "Refresh Premier League scores");
    expect(scoresBtn.getAttribute("title")).toMatch(/Does not acquire new fixtures or competitions/);
    expect(scoresBtn.textContent).toBe("");
    expect(screen.getByRole("button", { name: "Refresh all scores" })).toBeInTheDocument();
    expect(dupBtn).toHaveAttribute("aria-label", "Resolve Premier League duplicates");
    expect(dupBtn).toHaveAttribute("data-tooltip", "Resolve Premier League duplicates");
    expect(dupBtn.textContent).toBe("");
    expect(dateBtn).toHaveAttribute("aria-label", "Correct Premier League fixture dates");
    expect(dateBtn).toHaveAttribute("data-tooltip", "Correct Premier League fixture dates");
    expect(dateBtn.textContent).toBe("");

    // Start competition-scoped score refresh (stays running), then resolve duplicates & date correction.
    fireEvent.click(scoresBtn);
    await waitFor(() => expect(scoresBtn).toHaveAttribute("aria-busy", "true"));
    expect(dupBtn).toHaveAttribute("aria-busy", "false");

    fireEvent.click(dupBtn);
    await waitFor(() => expect(screen.getByTestId("competition-integrity-feedback")).toHaveTextContent(/2 conflicts resolved/));

    // Dismissing the running score refresh notification hides it without stopping the spinning icon.
    const dismissButtons = screen.getAllByRole("button", { name: "Dismiss notification" });
    expect(dismissButtons.length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("button", { name: /Dismiss all/ })).toBeInTheDocument();

    fireEvent.click(dismissButtons[0]);
    expect(scoresBtn).toHaveAttribute("aria-busy", "true");

    // Dismiss all remaining notifications.
    fireEvent.click(dateBtn);
    await waitFor(() => expect(screen.getByTestId("competition-integrity-feedback")).toHaveTextContent(/2 examined/));
    fireEvent.click(screen.getByRole("button", { name: /Dismiss all/ }));
    await waitFor(() => expect(screen.queryByTestId("competition-integrity-feedback")).not.toBeInTheDocument());

    // Finish the in-flight score refresh; its completion revision generates a fresh notification.
    await act(async () => {
      resolvePendingScore?.(new Response(JSON.stringify({
        run_id: "comp-score-1", status: "SUCCEEDED", date: "2026-09-29", timezone: "Africa/Lagos",
        competition_id: "comp-1", reused: false, recovered: 1, states: { VERIFIED: 1 },
      }), { status: 200, headers: { "Content-Type": "application/json" } }));
    });
    await waitFor(() => expect(screen.getByTestId("competition-integrity-feedback")).toHaveTextContent(/1 score updated/));
    expect(scoresBtn).toHaveAttribute("aria-busy", "false");

    // Dismissing completion persists in localStorage.
    fireEvent.click(screen.getByRole("button", { name: "Dismiss notification" }));
    expect(screen.queryByTestId("competition-integrity-feedback")).not.toBeInTheDocument();
  });

  it("submits only Awaiting Results fixture IDs even when team or status filters are active", async () => {
    window.localStorage?.clear?.();
    const original = fetch;
    const postedBodies: Array<Record<string, unknown>> = [];
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      if (url.includes("/v1/fixtures?")) {
        return Promise.resolve(new Response(JSON.stringify({
          date: "2026-09-29",
          groups: [{
            competition: { id: "comp-1", name: "Premier League", country: "England", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false }, availability_status: "FORECAST_AVAILABLE", sources: {} },
            fixtures: [
              { id: "await-1", kickoff_at: "2026-09-29T10:00:00Z", status: "SCHEDULED", lifecycle_state: "AWAITING_RESULT", result_score_basis: "UNKNOWN", home: { id: "h1", name: "Arsenal", crest_url: null }, away: { id: "a1", name: "Chelsea", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "FORECAST_AVAILABLE", forecast: null },
              { id: "await-2", kickoff_at: "2026-09-29T11:00:00Z", status: "SUSPENDED", lifecycle_state: "AWAITING_RESULT", result_score_basis: "UNKNOWN", home: { id: "h2", name: "Roma", crest_url: null }, away: { id: "a2", name: "Lazio", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "FORECAST_AVAILABLE", forecast: null },
              { id: "settled-1", kickoff_at: "2026-09-29T09:00:00Z", status: "FINISHED", lifecycle_state: "FINISHED", result_score_basis: "REGULATION_90", home: { id: "h3", name: "Inter", crest_url: null }, away: { id: "a3", name: "Milan", crest_url: null }, home_score: 1, away_score: 0, venue: null, round: null, forecast_availability: "FORECAST_AVAILABLE", forecast: null },
              { id: "live-1", kickoff_at: "2026-09-29T15:00:00Z", status: "LIVE", lifecycle_state: "LIVE", result_score_basis: "UNKNOWN", home: { id: "h4", name: "Porto", crest_url: null }, away: { id: "a4", name: "Braga", crest_url: null }, home_score: 0, away_score: 0, venue: null, round: null, forecast_availability: "FORECAST_AVAILABLE", forecast: null },
            ],
          }],
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      if (url.endsWith("/v1/score-refresh")) {
        postedBodies.push(JSON.parse(String(options?.body ?? "{}")));
        return Promise.resolve(new Response(JSON.stringify({
          run_id: "run-await-only", status: "SUCCEEDED", date: "2026-09-29", timezone: "Africa/Lagos",
          reused: false, recovered: 2, result: { outcome: "COMPLETE", selected: 2, resolved: 2, refreshed: 2 },
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      return original(input, options);
    }));

    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("4 matching fixtures of 4");
    // Filter UI down to Finished only — Refresh all scores must still submit both awaiting IDs.
    fireEvent.click(screen.getByRole("button", { name: /^Finished/ }));
    fireEvent.click(screen.getByRole("button", { name: "Refresh all scores" }));
    await waitFor(() => expect(postedBodies).toHaveLength(1));
    expect(postedBodies[0].fixture_ids).toEqual(["await-1", "await-2"]);
  });

  it("displays team league-position indicators for eligible fixtures and hides them when absent", async () => {
    const original = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      if (url.includes("/v1/fixtures?")) {
        return Promise.resolve(new Response(JSON.stringify({
          groups: [
            {
              competition: { id: "comp-league", name: "Premier League", country: "England", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: false, xg: false, team_stats: false }, availability_status: "NO_FORECAST", sources: {} },
              fixtures: [
                {
                  id: "fix-league", kickoff_at: "2026-09-29T14:00:00Z", status: "SCHEDULED", lifecycle_state: "UPCOMING", result_score_basis: "UNKNOWN",
                  home: { id: "h1", name: "Arsenal", crest_url: null, standing: { position: 2, label: "2nd in league standings", scope: "LEAGUE" } },
                  away: { id: "a1", name: "Chelsea", crest_url: null, standing: { position: 5, label: "5th in league standings", scope: "LEAGUE" } },
                  home_score: null, away_score: null, venue: null, round: "Regular Season - 6", forecast_availability: "NOT_ENOUGH_HISTORY", forecast: null,
                },
              ],
            },
            {
              competition: { id: "comp-cup", name: "FA Cup", country: "England", continent: "Europe", division: null, type: "CUP", season: "2026", availability: { fixtures: true, results: true, standings: false, h2h: false, forecast: false, xg: false, team_stats: false }, availability_status: "NO_STANDINGS", sources: {} },
              fixtures: [
                {
                  id: "fix-cup", kickoff_at: "2026-09-29T16:00:00Z", status: "SCHEDULED", lifecycle_state: "UPCOMING", result_score_basis: "UNKNOWN",
                  home: { id: "h2", name: "Leeds", crest_url: null },
                  away: { id: "a2", name: "Burnley", crest_url: null },
                  home_score: null, away_score: null, venue: null, round: "Quarter-finals", forecast_availability: "NOT_ENOUGH_HISTORY", forecast: null,
                },
              ],
            },
          ],
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      return original(input, options);
    }));

    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("2 matching fixtures of 2");

    const indicators = screen.getAllByTestId("team-standing-position");
    expect(indicators).toHaveLength(2);
    expect(indicators[0]).toHaveTextContent("2");
    expect(indicators[0]).toHaveAttribute("aria-label", "2nd in league standings");
    expect(indicators[1]).toHaveTextContent("5");
    expect(indicators[1]).toHaveAttribute("aria-label", "5th in league standings");
  });

  it("syncs ?date= in URL on date navigation, shows loading state, and renders error without stale fixtures on failure", async () => {
    const original = globalThis.fetch;
    let failTarget = false;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      if (url.includes("/v1/fixtures?")) {
        if (failTarget && url.includes("date=2026-09-28")) {
          return Promise.resolve(new Response(JSON.stringify({ error: "database unavailable" }), { status: 503 }));
        }
        return Promise.resolve(new Response(JSON.stringify({
          groups: [{
            competition: { id: "comp-1", name: "Premier League", country: "England", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: false, h2h: false, forecast: false, xg: false, team_stats: false }, availability_status: "NO_FORECAST", sources: {} },
            fixtures: [{ id: "f-29", kickoff_at: "2026-09-29T14:00:00Z", status: "SCHEDULED", lifecycle_state: "UPCOMING", result_score_basis: "UNKNOWN", home: { id: "h1", name: "Arsenal", crest_url: null }, away: { id: "a1", name: "Chelsea", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "NOT_ENOUGH_HISTORY", forecast: null }],
          }],
        }), { status: 200, headers: { "Content-Type": "application/json" } }));
      }
      return original(input, options);
    }));

    await act(async () => { render(<FixtureExplorer initialDate="2026-09-29" />); });
    await screen.findByText("1 matching fixture of 1");

    failTarget = true;
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(window.location.search).toContain("date=2026-09-28");
    expect(screen.queryByText("Arsenal")).not.toBeInTheDocument();
    expect(screen.getByText("Loading fixtures for 2026-09-28…", { selector: ".resource-state" })).toBeInTheDocument();

    await screen.findByText(/database unavailable/);
    expect(screen.queryByText("Arsenal")).not.toBeInTheDocument();
    expect(screen.getByText("Fixture count unavailable")).toBeInTheDocument();
  });
});
