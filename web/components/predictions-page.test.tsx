import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { committedChange, FakeEventSource } from "@/test-utils/fake-event-source";
import { PredictionsPage } from "@/components/predictions-page";

const source = {
  code: "tactical-quant",
  name: "TacticalQuant Lab",
  url: "https://example.com/source",
  public_predictions: true,
  prediction_date_available: true,
  login_required: false,
  paid_content: false,
  automated_access_status: "ALLOWED",
  adapter_status: "ENABLED",
  known_issues: "None",
  checked_at: "2026-09-28T04:00:00Z",
  tracked_selections: 482,
  settled_selections: 410,
  correct_selections: 246,
  settled_hit_rate: 0.6,
  matchforge_agreement_rate: 0.642,
};

const prediction = {
  id: "prediction-1",
  source: source.name,
  source_page: source.url,
  prediction_date: "2026-09-28",
  original_date_text: "28 Sep 2026",
  collected_at: "2026-09-28T08:15:00Z",
  fixture_id: "fixture-1",
  kickoff_at: "2026-09-28T15:00:00Z",
  competition: "Premier League",
  home_team: "Arsenal",
  away_team: "Chelsea",
  market: "RESULT_1X2",
  selection: "Home Win (Arsenal)",
  match_status: "MATCHED",
  matchforge_probability: 0.439,
  agreement: "AGREES",
};

describe("PredictionsPage", () => {
  beforeEach(() => {
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("external-prediction-sources")
        ? { sources: [source] }
        : { ...predictionPage([prediction], url), checkpoint: "v1;predictions=3" };
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }));
  });

  // Unmount before removing the EventSource stub: a subscription effect still
  // pending at the end of a test runs during unmount, and if it is the first
  // use of the tab's shared live-event manager, that manager would be created
  // disabled for every later test in this file.
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("reads history without starting settlement and submits one explicitly selected scope", async () => {
    let started = false;
    const run = {
      run_id: "settle", sync_type: "EXTERNAL_PREDICTION_SETTLEMENT", status: "SUCCEEDED",
      requested_at: "2026-09-28T12:00:00Z", started_at: null, finished_at: null,
      requested_date: null, error_message: null, log_path: null, parameters: {},
      summary: { settlement: { examined: 5, total: 5, counts: { NEWLY_SETTLED: 1, ALREADY_SETTLED: 1, CORRECTED: 1, FAILED: 1, FIXTURE_IDENTITY: 1 } } },
    };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST") {
        started = true;
        return Response.json({ ...run, status: "QUEUED", summary: {} }, { status: 202 });
      }
      if (url.includes("/admin/sync-runs")) return Response.json({ runs: started ? [run] : [], coverage: null,
        provider_configuration: { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" } });
      if (url.includes("/external-settlement/preview")) return Response.json({ total: 5, settled: 2, voided: 0, pending: 3, eligible: 1, blocked: {} });
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([{ ...prediction, settlement_state: "WON", settlement_verification_reason: "RESULT_CONFLICT" }], url));
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByText("Verification needed")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: /WON/ })).toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.some(([input, init]) => String(input).includes("/admin/") || init?.method === "POST")).toBe(false);

    const disclosure = screen.getByText("Settle predictions").closest("details")!;
    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    const panel = within(await screen.findByRole("region", { name: "External prediction settlement" }));
    expect(panel.getByLabelText("From")).toHaveValue("2026-09-28");
    fireEvent.change(panel.getByLabelText("Scope"), { target: { value: "full" } });
    fireEvent.change(panel.getByLabelText("Source code"), { target: { value: "r2bet" } });
    const submit = panel.getByRole("button", { name: "Settle Predictions" });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);
    fireEvent.click(submit);
    expect(await panel.findByText(/1 newly settled · 1 unchanged · 1 corrected · 1 unresolved · 1 failed/)).toBeInTheDocument();
    const posts = vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts).toHaveLength(1);
    expect(String(posts[0][0])).toContain("/v1/admin/sync/settle-external-predictions");
    expect(posts[0][1]?.body).toBe(JSON.stringify({ source: "r2bet" }));
  });

  it("renders selections whose source supplied no competition", async () => {
    const withoutCompetition = { ...prediction, id: "prediction-2", competition: "", home_team: "Everton", away_team: "Fulham" };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      return Response.json(url.includes("external-prediction-sources")
        ? { sources: [source] }
        : predictionPage([prediction, withoutCompetition], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);

    expect(await screen.findByRole("cell", { name: "Everton vs Fulham" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Not provided" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Premier League" })).toBeInTheDocument();
  });

  it("labels rivalries and sends the remembered rivalry filter to the server before pagination", async () => {
    const items = new Map<string, string>();
    vi.stubGlobal("localStorage", { getItem: (key: string) => items.get(key) ?? null, setItem: (key: string, value: string) => { items.set(key, value); }, removeItem: (key: string) => { items.delete(key); } });
    const derby = { id: "north-london-derby", name: "North London derby", kind: "DERBY", types: ["SAME_CITY"], summary: "Same-city derby." };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("external-prediction-sources") ? { sources: [source] } : predictionPage([{ ...prediction, rivalry: derby }], url);
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByTitle("Derby: North London derby")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Derbies and rivalries"), { target: { value: "exclude" } });
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).includes("/archive?") && String(input).includes("rivalry=exclude"))).toBe(true));
    expect(items.get("matchforge.rivalry-filter")).toBe("exclude");
    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    await waitFor(() => expect(items.has("matchforge.rivalry-filter")).toBe(false));
  });

  it("labels actual request state and capture/kickoff clocks without simulated controls", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByText("Records: Loaded")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /First capture \(Africa\/Lagos\)/ })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /Kickoff \(Africa\/Lagos\)/ })).toBeInTheDocument();
    expect(screen.queryByText(/Cluster Synced|Feed: Live|UTC\+0 London/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Empty State|Ingestion Skeleton/ })).not.toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "2026-09-28 09:15" })).toBeInTheDocument();
  });
  it("renders API-backed metrics, consensus, and selections without operational diagnostics", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);

    expect(screen.getByRole("heading", { name: "External predictions" })).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: "Arsenal vs Chelsea" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Multi-Source External Consensus" })).not.toBeInTheDocument();
    expect(screen.getByText("43.9%")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /TacticalQuant Lab/ })[0]).toHaveAttribute("href", source.url);
    expect(screen.queryByRole("heading", { name: "Source Access & Adapter Performance Audit" })).not.toBeInTheDocument();
    expect(screen.getByText("0.0%", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-28");
    expect(screen.getByRole("option", { name: "Unmapped Provider Market" })).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("external-predictions/archive?date=2026-09-28"),
      expect.any(Object),
    );
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/external-prediction-sources\?.*date_from=2026-09-28.*date_to=2026-09-28/),
      expect.any(Object),
    );
  });

  it("shows the complete filtered result in one table", async () => {
    const dailyPredictions = Array.from({ length: 129 }, (_, index) => ({
      ...prediction,
      id: `prediction-${index + 1}`,
      fixture_id: `fixture-${index + 1}`,
      home_team: `Home ${index + 1}`,
      away_team: `Away ${index + 1}`,
      collected_at: `2026-09-28T${String(index % 24).padStart(2, "0")}:15:00Z`,
    }));
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("external-prediction-sources")
        ? { sources: [source] }
        : predictionPage(dailyPredictions, String(input));
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(<PredictionsPage initialDate="2026-09-28" />);

    const table = await screen.findByLabelText("External selection records table");
    expect(table.querySelectorAll("tbody tr")).toHaveLength(129);
    expect(table.parentElement).toHaveTextContent("129 matching selections");
    expect(screen.queryByRole("button", { name: /Next page|Previous page/ })).toBeNull();
    expect(screen.queryByLabelText("Rows per page")).toBeNull();
  });

  it("reads a large day in chunks with one snapshot, renders a window of rows and can show them all", async () => {
    const rows = manyPredictions(450);
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      return new Response(JSON.stringify(url.includes("external-prediction-sources") ? { sources: [source] } : predictionPage(rows, url)), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    const table = await screen.findByLabelText("External selection records table");
    expect(table.parentElement).toHaveTextContent("450 matching selections · 200 loaded");
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    await waitFor(() => expect(table.parentElement).toHaveTextContent("400 loaded"));
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    await waitFor(() => expect(table.parentElement).not.toHaveTextContent(/\d+ loaded/));
    const continued = vi.mocked(fetch).mock.calls.map(([input]) => String(input)).filter((url) => url.includes("cursor="));
    expect(continued).toHaveLength(2);
    expect(continued.every((url) => url.includes("as_of=2026-09-28T20%3A00%3A00Z") && url.includes("limit=200"))).toBe(true);
    expect(table.querySelectorAll("tbody tr[data-row]").length).toBeLessThan(450);
    fireEvent.click(screen.getByLabelText(/Show every loaded row/));
    expect(table.querySelectorAll("tbody tr[data-row]")).toHaveLength(450);
    expect(table.querySelector("table")).toHaveAttribute("aria-rowcount", "451");
  }, 20_000);

  it("keeps loaded rows when a later chunk fails and retries that chunk", async () => {
    const rows = manyPredictions(250);
    let fail = true;
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("external-prediction-sources")) return new Response(JSON.stringify({ sources: [source] }), { status: 200 });
      if (url.includes("cursor=") && fail) return new Response(JSON.stringify({ error: "request timed out" }), { status: 504 });
      return new Response(JSON.stringify(predictionPage(rows, url)), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    const table = await screen.findByLabelText("External selection records table");
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    expect(await screen.findByText(/Loading more selections failed/)).toBeInTheDocument();
    expect(table.querySelectorAll("tbody tr[data-row]")).toHaveLength(200);
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(table.querySelectorAll("tbody tr[data-row]")).toHaveLength(250));
    expect(table.parentElement).toHaveTextContent("250 matching selections");
  }, 20_000);

  it("renders selections alongside all server consensus groups for the filtered archive", async () => {
    const consensus = Array.from({ length: 8 }, (_, index) => ({
      id: `fixture-${index}:RESULT_1X2`, fixture: `Verified Home ${index} vs Verified Away ${index}`,
      market: "RESULT_1X2", kickoff: prediction.kickoff_at, selection: "HOME_WIN",
      count: 2, total: 3, agreement: "AGREES", conflicting_sources: index === 0 ? 1 : 0,
    }));
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("external-prediction-sources") ? { sources: [source] } : {
        ...predictionPage([prediction], String(input)), consensus,
      };
      return new Response(JSON.stringify(payload), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("cell", { name: "Arsenal vs Chelsea" })).toBeInTheDocument();
    expect(screen.getAllByText(/^2 of 3 sources \(67%\)/)).toHaveLength(consensus.length);
    expect(screen.getAllByText(/1 excluded for contradictory picks/)).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Verified Home 7 vs Verified Away 7" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();
  });

  it("refreshes the selected day and source statistics with the same filters on a committed settlement", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });
    fireEvent.change(screen.getByLabelText("Search predictions"), { target: { value: "Arsenal" } });
    fireEvent.change(screen.getByLabelText("Settlement"), { target: { value: "WON" } });
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/archive\?date=2026-09-28&exclude_sources=soccervital%2Cpredictz&settlement=WON&search=Arsenal&limit=200$/), expect.any(Object),
    ));
    vi.mocked(fetch).mockClear();
    await waitFor(() => expect(FakeEventSource.latest()?.url).toContain("scopes=predictions"), { timeout: 3000 });
    FakeEventSource.latest().emit("change", committedChange("predictions", 4, { entity_type: "prediction", changes: ["settlement"], invalidates: ["predictions"], payload: { settlement_state: "WON" } }));
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(expect.stringContaining("external-prediction-sources?"), expect.any(Object));
      expect(fetch).toHaveBeenCalledWith(expect.stringContaining("external-predictions/archive?"), expect.any(Object));
    }, { timeout: 3000 });
    expect(screen.getByLabelText("Settlement")).toHaveValue("WON");
    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-28");
    expect(screen.queryByLabelText("All dates")).toBeNull();
  });

  it("moves one day at a time and keeps the table scoped to that day", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });

    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));

    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-27");
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("external-predictions/archive?date=2026-09-27"),
        expect.any(Object),
      );
    });

    expect(await screen.findByText("No external selections match the filters for 2026-09-27.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next day" }));
    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-28");
  });

  it("applies live filters and resets them without removing the daily scope", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });

    fireEvent.change(screen.getByLabelText("Competition"), { target: { value: "Premier League" } });
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("competition=Premier+League"),
        expect.any(Object),
      );
    });
    expect(screen.getByText("Comp:")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect(screen.getByLabelText("Competition")).toHaveValue("");
    expect(screen.queryByText("Comp:")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-28");
  });

  it("omits external anchor links when source_page is not http or https", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("external-prediction-sources")
        ? { sources: [source] }
        : predictionPage([{ ...prediction, source_page: "javascript:alert(1)" }], url);
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("cell", { name: "TacticalQuant Lab" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /TacticalQuant Lab/ })).toBeNull();
  });

  it("keeps loaded consensus visible on chunk-2 failure and distinguishes refresh failure + retry", async () => {
    const rows = manyPredictions(250);
    const consensus = [{
      id: "fixture-1:RESULT_1X2", fixture: "Arsenal vs Chelsea",
      market: "RESULT_1X2", kickoff: prediction.kickoff_at, selection: "HOME_WIN",
      count: 2, total: 3, agreement: "AGREES", conflicting_sources: 0,
    }];
    let failCursor = true;
    let failRefresh = false;
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("external-prediction-sources")) return new Response(JSON.stringify({ sources: [source] }), { status: 200 });
      if (url.includes("cursor=") && failCursor) return new Response(JSON.stringify({ error: "chunk timeout" }), { status: 504 });
      if (!url.includes("cursor=") && failRefresh) return new Response(JSON.stringify({ error: "refresh unavailable" }), { status: 503 });
      const page = predictionPage(rows, url);
      return new Response(JSON.stringify(!url.includes("cursor=") ? { ...page, consensus } : page), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("heading", { name: "Multi-Source External Consensus" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    expect(await screen.findByText(/Loading more selections failed: chunk timeout/)).toBeInTheDocument();
    // Already-loaded consensus cards remain visible when chunk-2 fails.
    expect(screen.getByRole("heading", { name: "Multi-Source External Consensus" })).toBeInTheDocument();

    failCursor = false;
    failRefresh = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh filtered data" }));
    expect(await screen.findByText(/Refreshing selections failed: refresh unavailable/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Multi-Source External Consensus" })).toBeInTheDocument();

    failRefresh = false;
    const callsBeforeRetry = vi.mocked(fetch).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByText(/Refreshing selections failed/)).toBeNull());
    // Retry re-ran the refresh (first chunk without cursor=), not loadMore.
    const retryArchiveCall = vi.mocked(fetch).mock.calls.slice(callsBeforeRetry).find(([input]) => String(input).includes("/archive?"));
    expect(String(retryArchiveCall?.[0])).not.toContain("cursor=");
  }, 20_000);

  it("applies the Model Agreement probability filter across API queries and resets while keeping the selected date", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });

    fireEvent.click(screen.getByRole("button", { name: "70%+" }));
    await waitFor(() => {
      const archiveCalls = vi.mocked(fetch).mock.calls
        .map(([input]) => String(input))
        .filter((url) => url.includes("/archive?"));
      expect(archiveCalls.some((url) => url.includes("min_probability=0.7"))).toBe(true);
    });

    expect(screen.getByRole("button", { name: "Remove Model Agreement filter" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect((screen.getByLabelText("Prediction day") as HTMLInputElement).value).toBe("2026-09-28");
    expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
  });

  it("renders dedicated provider mode with sub-nav, preserves day and lockedSource on reset, and separates settlement colors from agreement", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      const disagreeWon = {
        ...prediction,
        id: "sv-1",
        source: "SoccerVital",
        agreement: "DISAGREES",
        settlement_state: "WON",
      };
      const payload = url.includes("external-prediction-sources")
        ? { sources: [{ ...source, code: "soccervital", name: "SoccerVital" }] }
        : { ...predictionPage([disagreeWon], url), checkpoint: "v1;predictions=4" };
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    const { container } = render(<PredictionsPage initialDate="2026-09-28" lockedSource="soccervital" pageTitle="SoccerVital predictions" />);

    expect(screen.getByRole("heading", { name: "SoccerVital predictions" })).toBeInTheDocument();
    const subnav = screen.getByRole("navigation", { name: "External prediction sources" });
    expect(within(subnav).getByRole("link", { name: "Overview" })).toHaveAttribute("href", "/predictions");
    expect(within(subnav).getByRole("link", { name: "SoccerVital" })).toHaveAttribute("aria-current", "page");
    expect(within(subnav).getByRole("link", { name: "PredictZ" })).toHaveAttribute("href", "/predictions/predictz");

    const sourceSelect = screen.getByLabelText("Source") as HTMLSelectElement;
    expect(sourceSelect).toBeDisabled();
    expect(sourceSelect.value).toBe("soccervital");

    let badgeWrapper: Element | null = null;
    await waitFor(() => {
      badgeWrapper = container.querySelector("[data-settlement='WON']");
      expect(badgeWrapper).not.toBeNull();
    });
    expect(badgeWrapper!.className).toContain("emerald");

    // Expandable row details
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(document.querySelector("[data-detail-for='sv-1']")).not.toBeNull();

    // Reset filters preserves both selected day and lockedSource
    fireEvent.change(screen.getByLabelText("Market"), { target: { value: "CORRECT_SCORE" } });
    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect((screen.getByLabelText("Prediction day") as HTMLInputElement).value).toBe("2026-09-28");
    expect((screen.getByLabelText("Source") as HTMLSelectElement).value).toBe("soccervital");
    expect(screen.queryByRole("button", { name: "Import PredictZ HTML" })).toBeNull();
  });

  it("shows Import HTML button on PredictZ and uploads saved HTML", async () => {
    const fetchMock = vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/admin/api/external-sources/predictz/import-html") {
        return new Response(
          JSON.stringify({
            status: "IMPORTED",
            source: "predictz",
            prediction_date: "2026-12-10",
            parsed: 82,
            inserted: 82,
            existing: 0,
            competitions: ["Europa League", "Europa Conference League"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("external-prediction-sources")) {
        return new Response(JSON.stringify({ sources: [{ ...source, source_code: "predictz", name: "PredictZ" }] }), { status: 200 });
      }
      return new Response(JSON.stringify(predictionPage([], url)), { status: 200 });
    });

    render(<PredictionsPage initialDate="2026-12-10" lockedSource="predictz" />);
    expect(await screen.findByRole("button", { name: "Import PredictZ HTML" })).toBeInTheDocument();

    const fileInput = screen.getByLabelText("PredictZ HTML file") as HTMLInputElement;
    const htmlFile = new File(["<html><body>PredictZ</body></html>"], "predictz.html", { type: "text/html" });
    Object.defineProperty(htmlFile, "text", { value: async () => "<html><body>PredictZ</body></html>" });
    fireEvent.change(fileInput, { target: { files: [htmlFile] } });

    expect(await screen.findByText("Imported 82 predictions (2 leagues) for 2026-12-10")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/api/external-sources/predictz/import-html",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ html: "<html><body>PredictZ</body></html>" }),
      }),
    );
  });

  it("excludes soccervital and predictz on the overview page and includes them on dedicated pages", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });

    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("external-predictions/archive?date=2026-09-28&exclude_sources=soccervital%2Cpredictz"),
      expect.any(Object),
    );
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("external-prediction-sources?date_from=2026-09-28&date_to=2026-09-28&exclude_sources=soccervital%2Cpredictz"),
      expect.any(Object),
    );

    vi.mocked(fetch).mockClear();
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="soccervital" />);
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("external-predictions/archive?date=2026-09-28&source=soccervital"),
        expect.any(Object),
      );
    });
    const dedicatedUrls = vi.mocked(fetch).mock.calls.map(([input]) => String(input));
    expect(dedicatedUrls.every((url) => !url.includes("exclude_sources"))).toBe(true);
  });
});

// Serves the archive like the backend: the requested day, in chunks of `limit`
// after the cursor (a row index here), with the scope total and snapshot time.
function predictionPage(items: Record<string, unknown>[], url = "") {
  const query = new URL(url, "http://local").searchParams;
  const day = query.get("date");
  const scoped = day ? items.filter((item) => item.prediction_date === day) : items;
  const limit = Number(query.get("limit") ?? scoped.length);
  const start = Number(query.get("cursor") ?? 0);
  const next = start + limit < scoped.length ? String(start + limit) : null;
  return {
    predictions: scoped.slice(start, start + limit), ...(start === 0 ? { consensus: [] } : {}),
    total: scoped.length, next_cursor: next, as_of: "2026-09-28T20:00:00Z",
  };
}

function manyPredictions(count: number) {
  return Array.from({ length: count }, (_, index) => ({
    ...prediction, id: `prediction-${index + 1}`, fixture_id: `fixture-${index + 1}`,
    home_team: `Home ${index + 1}`, away_team: `Away ${index + 1}`,
  }));
}
