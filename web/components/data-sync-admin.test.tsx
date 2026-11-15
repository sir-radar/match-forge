import { within, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DataSyncAdmin } from "@/components/data-sync-admin";

const coverage = {
  eligible_history: 1000, excluded_history: 100, provisional_fixtures: 60,
  verified_provider_matches: 80, identity_conflicts: 2,
  historical_matches: 124806, competitions_with_history: 84, teams_with_10_matches: 934,
  teams_below_10_matches: 19, scheduled_fixtures: 22, forecast_available: 14,
  not_enough_history: 8, mapping_failures: 2, source_conflicts: 1,
  forecast_refresh_pending: 3, forecast_refresh_complete: 19,
  missing_live_scores: 3, fotmob_mapped: 100, fotmob_unmapped: 4,
  pitchapi_mapped: 80, pitchapi_unmapped: 8, fotmob_history: 60,
  pitchapi_history: 40, api_football_requests_used: 100,
  api_football_remaining: 0, api_football_exhausted: true,
};

describe("DataSyncAdmin", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows bounded background queue diagnostics without inventing quota or throughput", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      runs: [], provider_configuration: { fotmob_enabled: false, pitchapi_enabled: true, operational_sync_interval: "30s", history_sync_enabled: false, history_sync_interval: "1h0m0s" },
      coverage: { ...coverage, provider_history: [{
        provider: "pitchapi", pending: 323, running: 0, completed: 2, failed: 1, deferred: 3,
        oldest_pending_observed_at: "2026-10-13T08:00:00Z", completions_24_hours: 2,
        observed_seconds: 100, requests_used: 5, historical_requests_used: 3,
        remaining_requests: null, exhausted: false, deferred_until: null,
        completions_per_hour: null, estimated_drain_hours: null,
      }] },
    })));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByText("323 / 0 / 2")).toBeInTheDocument();
    expect(screen.getByText("1 / 3")).toBeInTheDocument();
    expect(screen.getByText("5 / 3")).toBeInTheDocument();
    expect(screen.getByText("Forecast refresh pending")).toBeInTheDocument();
    expect(screen.getByText("Forecast refresh complete")).toBeInTheDocument();
    expect(screen.getByText("Unknown")).toBeInTheDocument();
    expect(screen.getAllByText("Unavailable")).toHaveLength(2);
  });

  it("submits an exact fixture recheck through the result recovery action", async () => {
    const fixture = "10000000-0000-4000-8000-000000000001";
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") return json({
        run_id: "recovery-run", sync_type: "RESULT_RECOVERY", status: "QUEUED",
        requested_at: "2026-09-30T10:00:00Z", started_at: null, finished_at: null,
        requested_date: null, parameters: { fixture_id: fixture }, summary: {}, error_message: null, log_path: null,
      }, 202);
      return json({ runs: [], coverage });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const button = await screen.findByRole("button", { name: "Recheck fixture" });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Fixture ID"), { target: { value: fixture } });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/v1/admin/sync/result-recovery"),
      expect.objectContaining({ method: "POST", body: JSON.stringify({ fixture_id: fixture }) }),
    ));
  });

  it("reports recovered results separately from fetched resources", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      runs: [{
        run_id: "recovery-run", sync_type: "RESULT_RECOVERY", status: "FAILED",
        requested_at: "2026-09-30T10:00:00Z", started_at: "2026-09-30T10:00:01Z",
        finished_at: "2026-09-30T10:00:09Z", requested_date: null,
        parameters: { fixture_id: "10000000-0000-4000-8000-000000000001" },
        summary: {
          status: "COMPLETED_UNRESOLVED", request_outcome: "NOT_RETURNED", recovered: 0,
          corrected: 0, unresolved: 1, coordinated: 0, deferred_until: null,
          providers: { api_football: { successful_requests: 1, fetched: 312, recovered: 0 } },
          overdue: 7, runnable: 2, never_checked: 1,
        },
        error_message: "requested result was not recovered: NOT_RETURNED", log_path: null,
      }],
      coverage,
    })));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const panel = (await screen.findByRole("heading", { name: "Result recovery" })).closest("section");
    expect(panel).not.toBeNull();
    const metric = (term: string) => Array.from(panel!.querySelectorAll("dt"))
      .find((item) => item.textContent === term)?.nextElementSibling?.textContent;
    await waitFor(() => expect(metric("Request outcome")).toBe("NOT_RETURNED"));
    expect(metric("Results recovered")).toBe("0");
    expect(metric("Checked, still unresolved")).toBe("1");
    expect(metric("Provider retry after")).toBe("—");
    expect(metric("Due now")).toBe("2");
  });

  it("rejects malformed background diagnostics and offers status retry", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      runs: [], coverage: { ...coverage, provider_history: [{ provider: "pitchapi", pending: -1 }] },
    })));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("pending");
    expect(screen.getByText("History queue diagnostics are unavailable.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry status" })).toBeInTheDocument();
  });

  it("hides the settlement action when admin access is denied", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ error: "administrative access denied" }, 403)));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("administrative access denied");
    expect(screen.queryByRole("button", { name: "Settle Finished Predictions" })).toBeNull();
  });

  it("reports provider participation from the latest recovery run", async () => {
    const run = {
      run_id: "recovery-one", sync_type: "RESULT_RECOVERY", status: "SUCCEEDED",
      requested_at: "2026-09-30T10:00:00Z", requested_date: null, started_at: "2026-09-30T10:00:00Z",
      finished_at: "2026-09-30T10:01:00Z", parameters: {}, log_path: null, error_message: null,
      summary: {
        provider_participation: {
          api_football: { verified_candidates: 1651, identity_pending_candidates: 0, recovery_route: true, outcomes: { RECOVERED: 32 } },
          football_data_org: { verified_candidates: 5, identity_pending_candidates: 0, recovery_route: false, outcomes: {} },
        },
        provider_configuration: { api_football: { enabled: true, credential_present: true, request_window_days: 1 }, fotmob: { enabled: false } },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => json({ runs: [run], coverage })));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const toggle = await screen.findByText("Provider participation");
    fireEvent.click(toggle);
    const table = within(toggle.closest("details") as HTMLElement);
    expect(table.getByRole("row", { name: /^api_football/ })).toHaveTextContent("Enabled; requests within 1 day(s)");
    expect(table.getByRole("row", { name: /^api_football/ })).toHaveTextContent("RECOVERED 32");
    expect(table.getByRole("row", { name: /^football_data_org/ })).toHaveTextContent("No — mapping only");
    expect(table.getByRole("row", { name: /^fotmob/ })).toHaveTextContent("Disabled");
  });

  it("keeps the settlement action visible but disabled when status fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ error: "data synchronization failed" }, 500)));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("data synchronization failed");
    const button = screen.getByRole("button", { name: "Settle Finished Predictions" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("Sync status is unavailable. Use Retry status before settling.");
  });

  it("explains a settlement request the running API release does not support", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) =>
      init?.method === "POST" ? new Response("404 page not found", { status: 404 }) : json({ runs: [], coverage })));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const button = await screen.findByRole("button", { name: "Settle Finished Predictions" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("The running API does not support this action.");
  });

  it("submits settlement without date filters and shows durable partial results", async () => {
    const run = {
      run_id: "settlement-one", sync_type: "EXTERNAL_PREDICTION_SETTLEMENT",
      status: "FAILED", requested_at: "2026-09-30T10:00:00Z", requested_date: null,
      started_at: "2026-09-30T10:00:00Z", finished_at: "2026-09-30T10:01:00Z",
      parameters: {}, log_path: null, error_message: "One prediction failed",
      summary: { settlement: { examined: 4, total: 4, counts: { NEWLY_SETTLED: 2, FIXTURE_IDENTITY: 1, FAILED: 1 } } },
    };
    let started = false;
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") {
        started = true;
        return json({ ...run, status: "QUEUED", finished_at: null, summary: {}, error_message: null }, 202);
      }
      return json({ runs: started ? [run] : [], coverage });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const button = await screen.findByRole("button", { name: "Settle Finished Predictions" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    fireEvent.click(button);
    await screen.findByText(/Settlement finished with errors · Examined 4 of 4/);
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/v1/admin/sync/settle-external-predictions"), expect.objectContaining({ body: "{}" }));
    expect(screen.getByText("Newly settled")).toBeInTheDocument();
    expect(screen.getByText("Fixture association needs verification")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Retry$/ })).toBeEnabled();
  });

  it("renders every fixed action, coverage, history, and prevents duplicate submission", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") return json({
        run_id: "run-new", sync_type: "ALL_DATA", status: "QUEUED",
        requested_at: "2026-09-30T10:00:00Z", started_at: null, finished_at: null,
        requested_date: "2026-09-30", parameters: {}, summary: {}, error_message: null, log_path: null,
      }, 202);
      return json({ runs: [{
        run_id: "run-old", sync_type: "OPENFOOTBALL", status: "SUCCEEDED",
        requested_at: "2026-09-30T08:00:00Z", started_at: "2026-09-30T08:00:01Z",
        finished_at: "2026-09-30T08:01:01Z", requested_date: "2026-09-30", parameters: {},
        summary: { matches_inserted: 86, resources_cached: 420, source_revision: "abcdef123456", result_conflicts: 1 },
        error_message: null, log_path: ".local/sync-runs/run-old.log",
      }], coverage });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("heading", { name: "Historical Coverage" })).toBeInTheDocument();
    expect(screen.getByText("124,806")).toBeInTheDocument();
    expect(screen.getByLabelText("Backfill fixtures from")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Backfill fixtures from"), { target: { value: "2026-09-29" } });
    for (const name of ["Run MVP Sync", "Sync OpenFootball", "Sync Football-Data.co.uk", "Run All Historical Sources", "Refresh Forecasts", "Sync External Predictions", "Sync FotMob", "Sync PitchAPI", "Run Full Sync"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
    expect(screen.getAllByText("Disabled").length).toBeGreaterThanOrEqual(2);
    fireEvent.click(screen.getByRole("button", { name: "Run Full Sync" }));
    expect(await screen.findByText("Queued")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run MVP Sync" })).toBeDisabled();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/v1/admin/sync/all"),
      expect.objectContaining({ method: "POST", body: expect.stringContaining('"from_date"') }),
    ));
  });

  it.each([["fotmob", "FotMob"], ["pitchapi", "PitchAPI"]])(
    "starts %s season acquisition independently from date-range sync",
    async (provider, name) => {
      const run = {
        run_id: "history", sync_type: "HISTORY_BACKFILL", status: "QUEUED",
        requested_at: "2026-11-11T00:30:00Z", started_at: null, finished_at: null,
        requested_date: null, parameters: { provider, season: "2025/2026" },
        summary: {}, error_message: null, log_path: null,
      };
      const config = { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "30s" };
      const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) =>
        init?.method === "POST" ? json(run, 202) : json({ runs: [], coverage, provider_configuration: config }),
      );
      vi.stubGlobal("fetch", fetchMock);
      render(<DataSyncAdmin initialDate="2026-11-11" />);
      fireEvent.change(screen.getByLabelText("Backfill fixtures from"), { target: { value: "2026-11-10" } });
      fireEvent.change(screen.getByLabelText("Season"), { target: { value: "2025/2026" } });
      const button = screen.getByRole("button", { name: `Acquire ${name} History` });
      await waitFor(() => expect(button).toBeEnabled());
      fireEvent.click(button);

      expect(await screen.findByText("Queued")).toBeInTheDocument();
      expect(screen.getAllByRole("status").some((element) => element.textContent?.includes(`${name} History`))).toBe(true);
      expect(screen.getByRole("button", { name: `Sync ${name}` })).toBeEnabled();
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/v1/admin/sync/history"),
        expect.objectContaining({ method: "POST", body: JSON.stringify({ season: "2025/2026", provider }) }),
      );
    },
  );

  it("shows actionable API errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ error: "database unavailable" }, 503)));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("database unavailable");
    expect(screen.getByRole("button", { name: "Retry status" })).toBeInTheDocument();
  });

  it("rejects malformed eligibility metrics instead of showing misleading zeroes", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      runs: [], coverage: { ...coverage, eligible_history: null },
    })));
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("eligible_history");
    expect(screen.getByText("Coverage is unavailable.")).toBeInTheDocument();
  });

  it("shows internal history queue progress without changing top-level status", async () => {
    const active = {
      run_id: "run-active", sync_type: "MVP_SYNC", status: "RUNNING",
      requested_at: "2026-10-04T10:00:00Z", started_at: "2026-10-04T10:00:01Z",
      finished_at: null, requested_date: "2026-10-04", parameters: {}, summary: {},
      error_message: null, log_path: ".local/sync-runs/run-active.log",
      history_queue: { total: 227, pending: 181, running: 3, succeeded: 40, failed: 3 },
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST" && String(input).endsWith("/stop")) {
        return json({ ...active, status: "CANCELLED", finished_at: "2026-10-04T10:02:00Z", error_message: "stopped by operator" });
      }
      return json({ runs: [active], coverage });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<DataSyncAdmin initialDate="2026-09-30" />);

    expect(await screen.findByText("Running")).toBeInTheDocument();
    expect(screen.getByText("History queue: 40/227 succeeded, 3 running, 181 pending, 3 failed")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop sync" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/v1/admin/sync-runs/run-active/stop"),
      expect.objectContaining({ method: "POST" }),
    ));
  });

  it("retries failed and cancelled runs", async () => {
    const failed = {
      run_id: "run-failed", sync_type: "PITCHAPI_SYNC", status: "FAILED",
      requested_at: "2026-10-04T10:00:00Z", started_at: "2026-10-04T10:00:01Z",
      finished_at: "2026-10-04T10:01:00Z", requested_date: "2026-10-04",
      parameters: {}, summary: {}, error_message: "provider timeout", log_path: null,
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") return json({
        ...failed, run_id: "run-retry", status: "QUEUED", started_at: null,
        finished_at: null, error_message: null,
      }, 202);
      return json({ runs: [failed], coverage });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<DataSyncAdmin initialDate="2026-09-30" />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Queued")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/v1/admin/sync-runs/run-failed/retry"),
      expect.objectContaining({ method: "POST" }),
    );
  });
  it("shows independent bulk and provider lanes with lane-specific cancellation", async () => {
    const base = { requested_at: "2026-10-13T10:00:00Z", started_at: "2026-10-13T10:00:01Z", finished_at: null, requested_date: "2026-10-13", parameters: {}, summary: {}, error_message: null, log_path: null };
    const bulk = { ...base, run_id: "bulk", sync_type: "HISTORY_BACKFILL", status: "RUNNING" };
    const fotmob = { ...base, run_id: "fotmob", sync_type: "FOTMOB_SYNC", status: "RUNNING" };
    let stopped = false;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") { stopped = true; return json({ ...fotmob, status: "CANCELLED", finished_at: "2026-10-13T10:01:00Z" }); }
      return json({ runs: [bulk, stopped ? { ...fotmob, status: "CANCELLED", finished_at: "2026-10-13T10:01:00Z" } : fotmob], coverage });
    }));
    render(<DataSyncAdmin initialDate="2026-10-13" />);
    await screen.findByRole("button", { name: "Stop FotMob" });
    expect(screen.getByRole("button", { name: "Sync OpenFootball" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Sync FotMob" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Sync PitchAPI" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Stop FotMob" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Sync FotMob" })).toBeEnabled());
    expect(screen.getByRole("button", { name: "Sync OpenFootball" })).toBeDisabled();
  });

});

function json(value: object, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}
