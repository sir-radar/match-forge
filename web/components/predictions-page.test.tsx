import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { committedChange, FakeEventSource } from "@/test-utils/fake-event-source";
import { AppShell } from "@/components/app-shell";
import { PredictionsPage } from "@/components/predictions-page";

vi.mock("next/navigation", () => ({ usePathname: () => "/predictions" }));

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
      if (url.includes("/sync-runs/")) return Response.json(run);
      if (url.includes("/sync-runs")) return Response.json({ runs: started ? [run] : [], coverage: null,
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
    expect(await panel.findByText(/1 newly settled · 1 unchanged · 1 corrected · 1 unresolved · 1 failed/, {}, { timeout: 3000 })).toBeInTheDocument();
    const posts = vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts).toHaveLength(1);
    expect(String(posts[0][0])).toBe("/admin/api/sync/settle-external-predictions");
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
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).includes("/overview?") && String(input).includes("rivalry=exclude"))).toBe(true));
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
    expect(screen.getByText("Model influence: 0.00%")).toBeInTheDocument();
    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-28");
    expect(screen.getByRole("option", { name: "Unmapped Provider Market" })).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("external-predictions/overview?date=2026-09-28"),
      expect.any(Object),
    );
    expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).includes("external-prediction-sources"))).toBe(false);
  });

  it("shows the complete filtered result in one table", async () => {
    const dailyPredictions = Array.from({ length: 89 }, (_, index) => ({
      ...prediction,
      id: `prediction-${index + 1}`,
      fixture_id: `fixture-${index + 1}`,
      home_team: `Home ${index + 1}`,
      away_team: `Away ${index + 1}`,
      collected_at: `2026-09-28T${String(index % 24).padStart(2, "0")}:15:00Z`,
    }));
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const payload = predictionPage(dailyPredictions, String(input));
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(<PredictionsPage initialDate="2026-09-28" />);

    const table = await screen.findByLabelText("External selection records table");
    expect(table.querySelectorAll("tbody tr")).toHaveLength(89);
    expect(table.parentElement).toHaveTextContent("89 matching selections");
    expect(screen.queryByRole("button", { name: /Next page|Previous page/ })).toBeNull();
    expect(screen.queryByLabelText("Rows per page")).toBeNull();
  });

  it("reads a large day in chunks with one snapshot, renders a window of rows and can show them all", async () => {
    const rows = manyPredictions(350);
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      return new Response(JSON.stringify(predictionPage(rows, url)), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    const table = await screen.findByLabelText("External selection records table");
    expect(table.parentElement).toHaveTextContent("350 matching selections · 100 loaded");
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    await waitFor(() => expect(table.parentElement).toHaveTextContent("200 loaded"));
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    await waitFor(() => expect(table.parentElement).toHaveTextContent("300 loaded"));
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    await waitFor(() => expect(table.parentElement).not.toHaveTextContent(/\d+ loaded/));
    const continued = vi.mocked(fetch).mock.calls.map(([input]) => String(input)).filter((url) => url.includes("cursor="));
    expect(continued).toHaveLength(3);
    expect(continued.every((url) => url.includes("as_of=2026-09-28T20%3A00%3A00Z") && url.includes("limit=100"))).toBe(true);
    expect(table.querySelectorAll("tbody tr[data-row]").length).toBeLessThan(350);
    fireEvent.click(screen.getByLabelText(/Show every loaded row/));
    expect(table.querySelectorAll("tbody tr[data-row]")).toHaveLength(350);
    expect(table.querySelector("table")).toHaveAttribute("aria-rowcount", "351");
  }, 20_000);

  it("keeps loaded rows when a later chunk fails and retries that chunk", async () => {
    const rows = manyPredictions(150);
    let fail = true;
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("cursor=") && fail) return new Response(JSON.stringify({ error: "request timed out" }), { status: 504 });
      return new Response(JSON.stringify(predictionPage(rows, url)), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);
    const table = await screen.findByLabelText("External selection records table");
    fireEvent.click(screen.getByRole("button", { name: "Load more now" }));
    expect(await screen.findByText(/Loading more selections failed/, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(table.querySelectorAll("tbody tr[data-row]")).toHaveLength(100);
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(table.querySelectorAll("tbody tr[data-row]")).toHaveLength(150));
    expect(table.parentElement).toHaveTextContent("150 matching selections");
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
      expect.stringMatching(/overview\?date=2026-09-28&settlement=WON&search=Arsenal&limit=100$/), expect.any(Object),
    ));
    vi.mocked(fetch).mockClear();
    await waitFor(() => expect(FakeEventSource.latest()?.url).toContain("scopes=predictions"), { timeout: 3000 });
    FakeEventSource.latest().emit("change", committedChange("predictions", 4, { entity_type: "prediction", changes: ["settlement"], invalidates: ["predictions"], payload: { settlement_state: "WON" } }));
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(expect.stringContaining("external-predictions/overview?"), expect.any(Object));
    }, { timeout: 3000 });
    expect(screen.getByLabelText("Settlement")).toHaveValue("WON");
    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-28");
    expect(screen.queryByLabelText("All dates")).toBeNull();
  });

  it("finishes a slow read once and applies changes that arrived during it in one later read", async () => {
    const pending: Array<() => void> = [];
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => new Promise((resolve) => {
      pending.push(() => resolve(new Response(JSON.stringify({ ...predictionPage([prediction], String(input)), checkpoint: "v1;predictions=3" }), { status: 200 })));
    }));
    render(<PredictionsPage initialDate="2026-09-28" />);
    await waitFor(() => expect(pending).toHaveLength(1));
    pending[0]();
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });
    await waitFor(() => expect(FakeEventSource.latest()?.url).toContain("scopes=predictions"), { timeout: 3000 });
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await waitFor(() => expect(pending).toHaveLength(2));
    for (const sequence of [4, 5]) {
      FakeEventSource.latest().emit("change", committedChange("predictions", sequence, { entity_type: "prediction", changes: ["settlement"], invalidates: ["predictions"], payload: { settlement_state: "WON" } }));
      await new Promise((resolve) => setTimeout(resolve, 1_200));
    }
    expect(pending).toHaveLength(2);
    expect(vi.mocked(fetch).mock.calls[1][1]?.signal?.aborted).toBe(false);
    pending[1]();
    await waitFor(() => expect(pending).toHaveLength(3));
    pending[2]();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(pending).toHaveLength(3);
  }, 20_000);

  it("keeps the selections and says so when only the consensus is unavailable", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => new Response(JSON.stringify({
      ...predictionPage([prediction], String(input)), consensus: [], consensus_unavailable: true,
    }), { status: 200 }));
    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("cell", { name: "Arsenal vs Chelsea" })).toBeInTheDocument();
    expect(screen.getByText(/Consensus is temporarily unavailable/)).toBeInTheDocument();
  });

  it("moves one day at a time and keeps the table scoped to that day", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });

    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));

    expect(screen.getByLabelText("Prediction day")).toHaveValue("2026-09-27");
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("external-predictions/overview?date=2026-09-27"),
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
    const retryArchiveCall = vi.mocked(fetch).mock.calls.slice(callsBeforeRetry).find(([input]) => String(input).includes("/overview?"));
    expect(String(retryArchiveCall?.[0])).not.toContain("cursor=");
  }, 20_000);

  it("expands Multi-Source External Consensus by default and collapses/re-expands without extra requests", async () => {
    const consensus = [{
      id: "fixture-1:RESULT_1X2", fixture: "Arsenal vs Chelsea",
      market: "RESULT_1X2", kickoff: prediction.kickoff_at, selection: "HOME_WIN",
      count: 2, total: 3, agreement: "AGREES", conflicting_sources: 0,
    }];
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("external-prediction-sources")) return new Response(JSON.stringify({ sources: [source] }), { status: 200 });
      const page = predictionPage([prediction], url);
      return new Response(JSON.stringify({ ...page, consensus }), { status: 200 });
    });
    render(<PredictionsPage initialDate="2026-09-28" />);

    const heading = await screen.findByRole("heading", { name: "Multi-Source External Consensus" });
    const section = heading.closest("section");
    expect(section).not.toBeNull();
    const scoped = within(section!);

    const toggle = scoped.getByRole("button", { name: "Collapse Multi-Source External Consensus" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(toggle).toHaveAttribute("aria-controls", "consensus-content");
    expect(scoped.getByRole("heading", { name: "Arsenal vs Chelsea" })).toBeInTheDocument();
    expect(scoped.getByText("HOME_WIN")).toBeInTheDocument();
    expect(scoped.getByText(/2 of 3 sources \(67%\)/)).toBeInTheDocument();
    expect(scoped.getByText(/Agrees/)).toBeInTheDocument();

    const callsBeforeToggle = vi.mocked(fetch).mock.calls.length;

    fireEvent.click(toggle);
    const expandToggle = scoped.getByRole("button", { name: "Expand Multi-Source External Consensus" });
    expect(expandToggle).toHaveAttribute("aria-expanded", "false");
    expect(expandToggle).not.toHaveAttribute("aria-controls");
    expect(scoped.getByRole("heading", { name: "Multi-Source External Consensus" })).toBeInTheDocument();
    expect(scoped.getByText("Cluster Evaluation")).toBeInTheDocument();
    expect(scoped.getByText(/Threshold: 2\+ eligible sources/)).toBeInTheDocument();
    expect(scoped.queryByRole("heading", { name: "Arsenal vs Chelsea" })).not.toBeInTheDocument();
    expect(scoped.queryByText("HOME_WIN")).not.toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.length).toBe(callsBeforeToggle);

    fireEvent.click(expandToggle);
    const collapseToggle = scoped.getByRole("button", { name: "Collapse Multi-Source External Consensus" });
    expect(collapseToggle).toHaveAttribute("aria-expanded", "true");
    expect(collapseToggle).toHaveAttribute("aria-controls", "consensus-content");
    expect(scoped.getByRole("heading", { name: "Arsenal vs Chelsea" })).toBeInTheDocument();
    expect(scoped.getByText("HOME_WIN")).toBeInTheDocument();
    expect(scoped.getByText(/2 of 3 sources \(67%\)/)).toBeInTheDocument();
    expect(scoped.getByText(/Agrees/)).toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.length).toBe(callsBeforeToggle);
  });

  it("applies the Model Agreement probability filter across API queries and resets while keeping the selected date", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });

    fireEvent.click(screen.getByRole("button", { name: "70%+" }));
    await waitFor(() => {
      const archiveCalls = vi.mocked(fetch).mock.calls
        .map(([input]) => String(input))
        .filter((url) => url.includes("/overview?"));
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

    expect(await screen.findByText("Imported 82 predictions (2 leagues) for 2026-12-10 (82 new, 0 existing)")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/api/external-sources/predictz/import-html",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ html: "<html><body>PredictZ</body></html>" }),
      }),
    );
  });

  it("fetches overview, soccervital, and predictz exclusively from their dedicated endpoints", async () => {
    render(<PredictionsPage initialDate="2026-09-28" />);
    await screen.findByRole("cell", { name: "Arsenal vs Chelsea" });
    const overviewUrls = vi.mocked(fetch).mock.calls.map(([input]) => String(input));
    expect(overviewUrls.some((url) => url.includes("/v1/external-predictions/overview?date=2026-09-28&limit=100"))).toBe(true);
    expect(overviewUrls.some((url) => url.includes("/archive") || url.includes("external-prediction-sources"))).toBe(false);

    vi.mocked(fetch).mockClear();
    cleanup();
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="soccervital" />);
    await waitFor(() => {
      const urls = vi.mocked(fetch).mock.calls.map(([input]) => String(input));
      expect(urls.some((url) => url.includes("/v1/external-predictions/soccervital?date=2026-09-28&limit=100"))).toBe(true);
      expect(urls.every((url) => !url.includes("exclude_sources") && !url.includes("/archive") && !url.includes("external-prediction-sources"))).toBe(true);
    });

    vi.mocked(fetch).mockClear();
    cleanup();
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="predictz" />);
    await waitFor(() => {
      const urls = vi.mocked(fetch).mock.calls.map(([input]) => String(input));
      expect(urls.some((url) => url.includes("/v1/external-predictions/predictz?date=2026-09-28&limit=100"))).toBe(true);
      expect(urls.every((url) => !url.includes("exclude_sources") && !url.includes("/archive") && !url.includes("external-prediction-sources"))).toBe(true);
    });

    vi.mocked(fetch).mockClear();
    cleanup();
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="eaglepredict" />);
    await waitFor(() => {
      const urls = vi.mocked(fetch).mock.calls.map(([input]) => String(input));
      expect(urls.some((url) => url.includes("/v1/external-predictions/eaglepredict?date=2026-09-28&limit=100"))).toBe(true);
      expect(urls.every((url) => !url.includes("exclude_sources") && !url.includes("/archive") && !url.includes("external-prediction-sources"))).toBe(true);
    });

    vi.mocked(fetch).mockClear();
    cleanup();
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="statarea" />);
    await waitFor(() => {
      const urls = vi.mocked(fetch).mock.calls.map(([input]) => String(input));
      expect(urls.some((url) => url.includes("/v1/external-predictions/statarea?date=2026-09-28&limit=100"))).toBe(true);
      expect(urls.every((url) => !url.includes("exclude_sources") && !url.includes("/archive") && !url.includes("external-prediction-sources"))).toBe(true);
    });
  });

  it("retries transient 504 errors safely, isolates provider failures, and supports manual retry", async () => {
    let attempts = 0;
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/soccervital?")) {
        attempts += 1;
        if (attempts === 1) {
          return new Response(JSON.stringify({ error: "gateway timeout" }), { status: 504 });
        }
        return new Response(JSON.stringify(predictionPage([prediction], url)), { status: 200 });
      }
      return new Response(JSON.stringify({ error: "predictz unavailable" }), { status: 500 });
    });

    // Transient 504 on SoccerVital retries automatically once and recovers.
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="soccervital" />);
    expect(await screen.findByRole("cell", { name: "Arsenal vs Chelsea" })).toBeInTheDocument();
    expect(attempts).toBe(2);

    // Persistent 500 on PredictZ shows an error state with Retry without affecting other pages.
    cleanup();
    render(<PredictionsPage initialDate="2026-09-28" lockedSource="predictz" />);
    expect(await screen.findByText("External selections unavailable")).toBeInTheDocument();
    expect(screen.getByText("predictz unavailable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("cancels in-flight requests when changing the selected day", async () => {
    const signals: AbortSignal[] = [];
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/overview?") && init?.signal) {
        signals.push(init.signal);
        if (url.includes("date=2026-09-28")) {
          return new Promise<Response>(() => {});
        }
      }
      return Promise.resolve(new Response(JSON.stringify(predictionPage([prediction], url)), { status: 200 }));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    await waitFor(() => expect(signals).toHaveLength(1));
    expect(signals[0].aborted).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await waitFor(() => expect(signals[0].aborted).toBe(true));
    expect(await screen.findByText("No external selections match the filters for 2026-09-27.")).toBeInTheDocument();
  });

  it("triggers Resolve Awaiting Fixture Reviews, polls until completion, and shows summary", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/api/sync/recover-external-fixture-reviews") && init?.method === "POST") {
        return Response.json({
          run_id: "run-rec-1",
          sync_type: "EXTERNAL_MATCH_RECOVERY",
          status: "SUCCEEDED",
          initiator: "LOCAL_ADMIN_BROWSER",
          parameters: {},
          summary: {
            recovery: {
              records_checked: 23,
              matched: 14,
              duplicate_groups_resolved: 4,
              missing_fixtures_recovered: 2,
              owner_decision_required: 3,
            },
          },
          requested_at: "2026-09-28T20:00:00Z",
        });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([prediction], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    const button = await screen.findByRole("button", { name: "Resolve Awaiting Fixture Reviews" });
    expect(button.textContent).toBe("");
    expect(button).toHaveAttribute("data-tooltip", "Resolve Awaiting Fixture Reviews");
    expect(button).toHaveAttribute("title", "Resolve Awaiting Fixture Reviews");
    fireEvent.click(button);

    expect(
      await screen.findByText(/23 reviewed · 14 automatically matched · 4 duplicate groups resolved · 2 fixtures recovered · 3 still require review/),
    ).toBeInTheDocument();
  });

  it("attaches to an active settlement run on 409 conflict, polls until completion, and refreshes predictions", async () => {
    let settled = false;
    let pollCount = 0;
    const activeRun = {
      run_id: "00000000-0000-0000-0000-000000000099",
      sync_type: "EXTERNAL_PREDICTION_SETTLEMENT",
      status: "RUNNING",
      requested_at: "2026-09-28T12:00:00Z",
      started_at: "2026-09-28T12:00:01Z",
      finished_at: null,
      requested_date: null,
      error_message: null,
      log_path: null,
      parameters: {},
      summary: { current_phase: "Evaluating predictions" },
    };
    const finishedRun = {
      ...activeRun,
      status: "SUCCEEDED",
      finished_at: "2026-09-28T12:00:05Z",
      summary: { settlement: { examined: 2, total: 2, counts: { NEWLY_SETTLED: 2 } } },
    };

    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/api/sync/settle-external-predictions") && init?.method === "POST") {
        return Response.json({ error: "already running", active_run: activeRun }, { status: 409 });
      }
      if (url.endsWith(`/admin/api/sync-runs/${activeRun.run_id}`)) {
        pollCount += 1;
        if (pollCount >= 2) {
          settled = true;
          return Response.json(finishedRun);
        }
        return Response.json(activeRun);
      }
      if (url.includes("/admin/api/sync-runs")) {
        return Response.json({ runs: [], coverage: null, provider_configuration: { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" } });
      }
      if (url.includes("/admin/api/external-settlement/preview")) {
        return Response.json({ total: 2, settled: settled ? 2 : 0, voided: 0, pending: settled ? 0 : 2, eligible: settled ? 0 : 2, blocked: {} });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([{ ...prediction, settlement_state: settled ? "WON" : "PENDING" }], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("cell", { name: /PENDING/i })).toBeInTheDocument();

    const disclosure = screen.getByText("Settle predictions").closest("details")!;
    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    const panel = within(await screen.findByRole("region", { name: "External prediction settlement" }));
    const submit = panel.getByRole("button", { name: "Settle Predictions" });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);

    expect(await panel.findByText(/2 newly settled/, {}, { timeout: 4000 })).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: /WON/i })).toBeInTheDocument();
  });

  it("refuses to attach to an unrelated 409 sync_type and surfaces the blocking error", async () => {
    const otherRun = {
      run_id: "00000000-0000-0000-0000-000000000101",
      sync_type: "EXTERNAL_PREDICTIONS",
      status: "RUNNING",
      requested_at: "2026-09-28T12:00:00Z",
      started_at: "2026-09-28T12:00:01Z",
      finished_at: null,
      requested_date: null,
      error_message: null,
      log_path: null,
      parameters: {},
      summary: {},
    };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/api/sync/settle-external-predictions") && init?.method === "POST") {
        return Response.json({ error: "External prediction collection is already running on this lane.", active_run: otherRun }, { status: 409 });
      }
      if (url.includes("/admin/api/sync-runs")) {
        return Response.json({ runs: [], coverage: null, provider_configuration: { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" } });
      }
      if (url.includes("/admin/api/external-settlement/preview")) {
        return Response.json({ total: 2, settled: 0, voided: 0, pending: 2, eligible: 2, blocked: {} });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([prediction], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    const disclosure = screen.getByText("Settle predictions").closest("details")!;
    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    const panel = within(await screen.findByRole("region", { name: "External prediction settlement" }));
    const submit = panel.getByRole("button", { name: "Settle Predictions" });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);

    expect(await panel.findByText("External prediction collection is already running on this lane.")).toBeInTheDocument();
    expect(panel.queryByText(/^Settling$/)).not.toBeInTheDocument();
    expect(submit).toBeEnabled();
  });

  it("stops polling after consecutive poll errors, re-enables Settle Predictions, and allows retry", async () => {
    let attempt = 0;
    const queuedRun = {
      run_id: "00000000-0000-0000-0000-000000000102",
      sync_type: "EXTERNAL_PREDICTION_SETTLEMENT",
      status: "QUEUED",
      requested_at: "2026-09-28T12:00:00Z",
      started_at: null,
      finished_at: null,
      requested_date: null,
      error_message: null,
      log_path: null,
      parameters: {},
      summary: {},
    };
    const succeededRun = {
      ...queuedRun,
      status: "SUCCEEDED",
      finished_at: "2026-09-28T12:00:10Z",
      summary: { settlement: { examined: 1, total: 1, counts: { NEWLY_SETTLED: 1 } } },
    };

    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/api/sync/settle-external-predictions") && init?.method === "POST") {
        attempt += 1;
        return Response.json(attempt === 1 ? queuedRun : succeededRun, { status: 202 });
      }
      if (url.endsWith(`/admin/api/sync-runs/${queuedRun.run_id}`)) {
        return Response.json({ error: "Temporary gateway error" }, { status: 502 });
      }
      if (url.includes("/admin/api/sync-runs")) {
        return Response.json({ runs: [], coverage: null, provider_configuration: { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" } });
      }
      if (url.includes("/admin/api/external-settlement/preview")) {
        return Response.json({ total: 1, settled: 0, voided: 0, pending: 1, eligible: 1, blocked: {} });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([prediction], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    const disclosure = screen.getByText("Settle predictions").closest("details")!;
    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    const panel = within(await screen.findByRole("region", { name: "External prediction settlement" }));
    const submit = panel.getByRole("button", { name: "Settle Predictions" });
    await waitFor(() => expect(submit).toBeEnabled());

    fireEvent.click(submit);
    expect(await panel.findByText("Temporary gateway error", {}, { timeout: 8000 })).toBeInTheDocument();
    await waitFor(() => expect(submit).toBeEnabled());

    fireEvent.click(submit);
    expect(await panel.findByText(/1 newly settled/)).toBeInTheDocument();
  }, 12000);

  it("syncs SettlementPanel scope and reloads preview when date or source filters change", async () => {
    const previewUrls: string[] = [];
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/admin/api/sync-runs")) {
        return Response.json({ runs: [], coverage: null, provider_configuration: { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" } });
      }
      if (url.includes("/admin/api/external-settlement/preview")) {
        previewUrls.push(url);
        return Response.json({ total: 2, settled: 1, voided: 0, pending: 1, eligible: 1, blocked: {} });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([prediction], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    const disclosure = screen.getByText("Settle predictions").closest("details")!;
    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    const panel = within(await screen.findByRole("region", { name: "External prediction settlement" }));
    await waitFor(() => expect(panel.getByLabelText("From")).toHaveValue("2026-09-28"));

    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    fireEvent.change(screen.getByLabelText("Source"), { target: { value: "tactical-quant" } });

    await waitFor(() => {
      const updated = within(screen.getByRole("region", { name: "External prediction settlement" }));
      expect(updated.getByLabelText("From")).toHaveValue("2026-09-27");
      expect(updated.getByLabelText("To")).toHaveValue("2026-09-27");
      expect(updated.getByLabelText("Source code")).toHaveValue("tactical-quant");
    });
    expect(previewUrls.some((u) => u.includes("from_date=2026-09-27") && u.includes("date=2026-09-27") && u.includes("source=tactical-quant"))).toBe(true);
  });

  it("displays BTFStats label in the Source select on /predictions/btfstats", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("external-prediction-sources")
        ? { sources: [{ ...source, code: "btfstats", name: "BTFStats" }] }
        : { ...predictionPage([], url), checkpoint: "v1;predictions=5" };
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(<PredictionsPage initialDate="2026-12-16" lockedSource="btfstats" pageTitle="BTFStats predictions" />);
    const sourceSelect = screen.getByLabelText("Source") as HTMLSelectElement;
    expect(sourceSelect).toBeDisabled();
    expect(sourceSelect.value).toBe("btfstats");
    expect(sourceSelect.options[0]?.textContent).toBe("BTFStats");
  });

  it("renders a Derived badge for scoreline-derived selections and exposes derived market filters", async () => {
    const derivedRow = {
      ...prediction,
      id: "pred-derived-1",
      prediction_date: "2026-12-16",
      source: "btfstats",
      market: "TEAM_GOALS",
      selection: "HOME_OVER_0_5",
      provider_metadata: {
        provenance: "SCORELINE_DERIVED",
        predicted_scoreline: "1-3",
      },
    };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("external-prediction-sources")
        ? { sources: [{ ...source, code: "btfstats", name: "BTFStats" }] }
        : { ...predictionPage([derivedRow], url), checkpoint: "v1;predictions=1" };
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(<PredictionsPage initialDate="2026-12-16" lockedSource="btfstats" pageTitle="BTFStats predictions" />);
    expect(await screen.findByText("Derived")).toBeInTheDocument();
    const marketSelect = screen.getByLabelText("Market") as HTMLSelectElement;
    const optionValues = Array.from(marketSelect.options).map((opt) => opt.value);
    expect(optionValues).toContain("TEAM_GOALS");
    expect(optionValues).toContain("TEAM_TO_SCORE");
    expect(optionValues).toContain("ODD_EVEN_GOALS");
    expect(optionValues).toContain("GOALS_BTTS");
  });

  it("loads settlement status when sync-runs includes HIGH_PROBABILITY_SETTLEMENT and SOCCERWAY_STANDINGS", async () => {
    const makeRun = (run_id: string, sync_type: string) => ({
      run_id,
      sync_type,
      status: "SUCCEEDED",
      requested_at: "2026-12-17T06:00:00Z",
      started_at: "2026-12-17T06:00:01Z",
      finished_at: "2026-12-17T06:00:10Z",
      requested_date: null,
      error_message: null,
      log_path: null,
      parameters: {},
      summary: {},
    });
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/admin/api/sync-runs")) {
        return Response.json({
          runs: [
            makeRun("00000000-0000-0000-0000-000000000201", "HIGH_PROBABILITY_SETTLEMENT"),
            makeRun("00000000-0000-0000-0000-000000000202", "SOCCERWAY_STANDINGS"),
          ],
          coverage: null,
          provider_configuration: { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" },
        });
      }
      if (url.includes("/admin/api/external-settlement/preview")) {
        return Response.json({ total: 4, eligible: 2, settled: 1, voided: 0, pending: 3, blocked: {} });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([prediction], url));
    });

    render(<PredictionsPage initialDate="2026-12-17" />);
    const disclosure = screen.getByText("Settle predictions").closest("details")!;
    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    const panel = within(await screen.findByRole("region", { name: "External prediction settlement" }));
    expect(await panel.findByRole("button", { name: "Settle Predictions" })).toBeEnabled();
    expect(screen.queryByText(/invalid sync_type/i)).toBeNull();
  });

  it("removes an external prediction from the selected day with confirmation and supports undo", async () => {
    let dismissed = false;
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/dismiss") && init?.method === "POST") {
        dismissed = true;
        return Response.json({ prediction_id: "prediction-1", date: "2026-09-28", status: "dismissed", already_applied: false });
      }
      if (url.endsWith("/restore") && init?.method === "POST") {
        dismissed = false;
        return Response.json({ prediction_id: "prediction-1", date: "2026-09-28", status: "restored", already_applied: false });
      }
      if (url.includes("/admin/api/external-predictions/dismissed")) {
        return Response.json({
          date: "2026-09-28",
          items: dismissed ? [{
            prediction_id: "prediction-1",
            source_code: source.code,
            source_name: source.name,
            competition: "Premier League",
            home_team: "Arsenal",
            away_team: "Chelsea",
            market: "RESULT_1X2",
            selection: "Home Win (Arsenal)",
            dismissed_date: "2026-09-28",
            reason: "Removed from selected day view",
            dismissed_at: "2026-09-28T10:00:00Z",
          }] : [],
        });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage(dismissed ? [] : [prediction], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("cell", { name: /Arsenal vs Chelsea/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Remove Arsenal vs Chelsea from 2026-09-28" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm remove Arsenal vs Chelsea from 2026-09-28" }));

    expect(await screen.findByText(/Removed Arsenal vs Chelsea from 2026-09-28/)).toBeInTheDocument();
    expect(screen.queryByRole("cell", { name: /Arsenal vs Chelsea/ })).toBeNull();

    // Undo restores the entry
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText(/Restored Arsenal vs Chelsea to 2026-09-28/)).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: /Arsenal vs Chelsea/ })).toBeInTheDocument();
  });

  it("keeps the row visible and reports an error if removing from day fails", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/dismiss") && init?.method === "POST") {
        return Response.json({ error: "Removal failed" }, { status: 500 });
      }
      if (url.includes("external-prediction-sources")) return Response.json({ sources: [source] });
      return Response.json(predictionPage([prediction], url));
    });

    render(<PredictionsPage initialDate="2026-09-28" />);
    expect(await screen.findByRole("cell", { name: /Arsenal vs Chelsea/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Remove Arsenal vs Chelsea from 2026-09-28" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm remove Arsenal vs Chelsea from 2026-09-28" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Removal failed");
    expect(screen.getByRole("cell", { name: /Arsenal vs Chelsea/ })).toBeInTheDocument();
  });

  it("supports Back to top in AppShell while preserving filters and focusing main", async () => {
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
    vi.stubGlobal("scrollTo", vi.fn());
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false })));

    const { unmount } = render(
      <AppShell>
        <PredictionsPage initialDate="2026-09-28" />
      </AppShell>,
    );

    expect(await screen.findByRole("cell", { name: /Arsenal vs Chelsea/ })).toBeInTheDocument();
    const searchInput = screen.getByLabelText("Search predictions") as HTMLInputElement;
    fireEvent.change(searchInput, { target: { value: "Arsenal" } });
    expect(searchInput.value).toBe("Arsenal");
    expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

    Object.defineProperty(window, "scrollY", { configurable: true, value: 350 });
    act(() => window.dispatchEvent(new Event("scroll")));

    fireEvent.click(screen.getByRole("button", { name: "Back to top" }));
    expect(window.scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(document.activeElement).toBe(document.querySelector("main"));
    expect(searchInput.value).toBe("Arsenal");
    unmount();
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
    predictions: scoped.slice(start, start + limit),
    ...(start === 0 ? {
      consensus: [],
      sources: [{ code: source.code, name: source.name, tracked_selections: scoped.length }],
    } : {}),
    total: scoped.length, next_cursor: next, as_of: "2026-09-28T20:00:00Z",
  };
}

function manyPredictions(count: number) {
  return Array.from({ length: count }, (_, index) => ({
    ...prediction, id: `prediction-${index + 1}`, fixture_id: `fixture-${index + 1}`,
    home_team: `Home ${index + 1}`, away_team: `Away ${index + 1}`,
  }));
}
