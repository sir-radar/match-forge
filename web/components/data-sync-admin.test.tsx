import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
const config = { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "1m0s" };
const base = { requested_date: null, parameters: {}, summary: {}, error_message: null, log_path: null };
const run = (id: string, type: string, status: string, extra: object = {}) => ({
  ...base, run_id: id, sync_type: type, status, requested_at: "2026-09-30T10:00:00Z",
  started_at: "2026-09-30T10:00:01Z", finished_at: ["QUEUED", "RUNNING"].includes(status) ? null : "2026-09-30T10:01:00Z", ...extra,
});
const preview = { total: 10, settled: 6, voided: 0, eligible: 2, pending: 4, blocked: { MATCH_NOT_FINISHED: 2, FIXTURE_IDENTITY: 2 } };

type Route = (url: string, init?: RequestInit) => Response | undefined;

// Routes each API path to a response; anything unexpected fails loudly.
function serve(options: { runs?: object[]; history?: object[]; status?: Response; post?: Route; extra?: Route } = {}) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    if (init?.method === "POST") return options.post?.(url, init) ?? json({ error: "unexpected" }, 500);
    const custom = options.extra?.(url, init);
    if (custom) return custom;
    if (url.includes("/v1/admin/sync-runs/history")) return json({ items: (options.history ?? []).map((item) => ({ retryable: false, ...item })), page_size: 25, total: (options.history ?? []).length, next_cursor: null, observed_at: "2026-09-30T10:00:00Z" });
    if (url.includes("/v1/admin/sync-runs")) return options.status?.clone() ?? json({ runs: options.runs ?? [], coverage, provider_configuration: config });
    if (url.includes("/v1/admin/external-settlement/preview")) return json(preview);
    if (url.includes("/v1/fixtures")) return json({ groups: [] });
    return json({ error: `unexpected ${url}` }, 500);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

describe("DataSyncAdmin", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is a concise dashboard without routine provider fetch controls", async () => {
    serve();
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByRole("heading", { name: "Data Sync", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Needs attention" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View Live Sync" })).toHaveAttribute("href", "/admin/live-sync");
    expect(screen.queryByRole("button", { name: /Sync FotMob|Sync PitchAPI|Fetch FotMob/ })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Live fixtures and scores" })).toBeNull();
    expect(screen.queryByText(/Market readiness/i)).toBeNull();
    await waitFor(() => expect(screen.getByText("Live matches without a score").nextElementSibling).toHaveTextContent("3"));
  });

  // The loaded page holds only the latest runs; 24-hour counts come from the backend.
  it("counts the last 24 hours from the backend, not from the loaded runs", async () => {
    const operations = { window_hours: 24, since: "2026-09-29T10:00:00Z", queued: 1, running: 3, succeeded: 1280, failed: 28, cancelled: 40 };
    serve({ status: json({ runs: [run("one", "FOTMOB_SYNC", "SUCCEEDED")], coverage: null, coverage_status: "COMPUTING", coverage_computed_at: null, operations_24h: operations, provider_configuration: config }) });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    await waitFor(() => expect(screen.getByText("Operations in the last 24 hours").nextElementSibling).toHaveTextContent("1,280 succeeded · 28 failed"));
    expect(screen.getByText("40 cancelled · 4 queued or running")).toBeInTheDocument();
    expect(screen.getByText("28 operations failed in the last 24 hours.")).toBeInTheDocument();
    expect(screen.getByText(/Coverage is being calculated/)).toBeInTheDocument();
  });

  it("uses the server-rendered settlement counts without requesting them on mount", async () => {
    const { calls } = serve();
    render(<DataSyncAdmin initialDate="2026-09-30" initialSettlement={preview} />);
    expect(await screen.findByText("2 predictions are ready to settle.")).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(calls.some((call) => call.url.includes("/external-settlement/preview"))).toBe(false);
  });

  it("lists what needs attention with a link to act on it", async () => {
    serve({ runs: [run("recovery", "RESULT_RECOVERY", "SUCCEEDED", { summary: { overdue: 7, runnable: 2, recovered: 1, identity_pending: 3 } })] });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const attention = within((await screen.findByRole("heading", { name: "Needs attention" })).closest("section")!);
    expect(await attention.findByText("Check results for 7 overdue fixtures.")).toBeInTheDocument();
    expect(attention.getByRole("link", { name: "Retry unresolved results" })).toHaveAttribute("href", "#result-recovery-title");
    expect(attention.getByRole("link", { name: "Open Resolution Center" })).toHaveAttribute("href", "/admin/resolution");
    expect(await attention.findByText("2 predictions are ready to settle.")).toBeInTheDocument();
  });

  it("starts recovery for all unresolved results, a date and a searched fixture", async () => {
    const fixture = { id: "10000000-0000-4000-8000-000000000001", kickoff_at: "2026-09-30T14:00:00Z", status: "SCHEDULED", home: { id: "h", name: "Arsenal", crest_url: null }, away: { id: "a", name: "Chelsea", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "SOURCE_DATA_INCOMPLETE", forecast: null };
    const competition = { id: "c", name: "Premier League", country: "England", continent: "Europe", division: 1, type: "league", season: "2026/27", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: true }, availability_status: "AVAILABLE", sources: {} };
    const { calls } = serve({
      post: () => json(run("recovery-new", "RESULT_RECOVERY", "QUEUED"), 202),
      extra: (url) => url.includes("/v1/fixtures?") ? json({ groups: [{ competition, fixtures: [fixture] }] }) : undefined,
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const panel = within((await screen.findByRole("heading", { name: "Result recovery" })).closest("section")!);
    await waitFor(() => expect(panel.getByRole("button", { name: "Retry unresolved results" })).toBeEnabled());
    fireEvent.change(panel.getByLabelText("Search team or competition"), { target: { value: "arsenal premier" } });
    fireEvent.change(await panel.findByLabelText("Fixture"), { target: { value: fixture.id } });
    expect(panel.getByRole("option", { name: /Arsenal v Chelsea · Premier League · .* · no result yet/ })).toBeInTheDocument();
    fireEvent.click(panel.getByRole("button", { name: "Recheck result" }));
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/v1/admin/sync/result-recovery") && call.init?.body === JSON.stringify({ fixture_id: fixture.id }))).toBe(true));
    expect(panel.queryByLabelText("Fixture ID")).toBeNull();
  });

  it("previews the settlement scope and settles it with one action", async () => {
    let started = false;
    const finished = run("settle", "EXTERNAL_PREDICTION_SETTLEMENT", "SUCCEEDED", { summary: { settlement: { examined: 4, total: 4, counts: { NEWLY_SETTLED: 2, FIXTURE_IDENTITY: 2 } } } });
    const { calls } = serve({
      post: () => { started = true; return json(run("settle", "EXTERNAL_PREDICTION_SETTLEMENT", "QUEUED"), 202); },
      extra: (url) => url.includes("/v1/admin/sync-runs") && !url.includes("history") && started ? json({ runs: [finished], coverage, provider_configuration: config }) : undefined,
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const panel = within((await screen.findByRole("heading", { name: "Settle predictions" })).closest("section")!);
    expect(await panel.findByText("Ready to settle now")).toBeInTheDocument();
    fireEvent.click(panel.getByText("Why predictions are pending"));
    expect(panel.getByText("Fixture not identified: 2")).toBeInTheDocument();
    fireEvent.change(panel.getByLabelText("From"), { target: { value: "2026-09-28" } });
    fireEvent.change(panel.getByLabelText("To"), { target: { value: "2026-09-30" } });
    await waitFor(() => expect(calls.some((call) => call.url.includes("preview?from_date=2026-09-28&date=2026-09-30"))).toBe(true));
    const button = panel.getByRole("button", { name: "Settle Predictions" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await panel.findByText(/Settlement completed · 4 of 4 checked · 2 newly settled/)).toBeInTheDocument();
    const posts = calls.filter((call) => call.init?.method === "POST");
    expect(posts).toHaveLength(1);
    expect(posts[0].url).toContain("/v1/admin/sync/settle-external-predictions");
    expect(posts[0].init?.body).toBe(JSON.stringify({ from_date: "2026-09-28", date: "2026-09-30" }));
  });

  it("keeps settlement visible but disabled when status fails, and hides it when access is denied", async () => {
    serve({ status: json({ error: "data synchronization failed" }, 500) });
    const { unmount } = render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByText(/data synchronization failed/)).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Settle Predictions" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("Sync status is unavailable. Use Retry status before settling.");
    unmount();
    serve({ status: json({ error: "administrative access denied" }, 403) });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByText(/administrative access denied/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Settle Predictions" })).toBeNull();
  });

  it("explains a settlement request the running API release does not support", async () => {
    serve({ post: () => new Response("404 page not found", { status: 404 }) });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const button = await screen.findByRole("button", { name: "Settle Predictions" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText(/The running API does not support this action/)).toBeInTheDocument();
  });

  it("pages, filters and retries through the backend audit log", async () => {
    const failed = run("run-failed", "PITCHAPI_SYNC", "FAILED", { error_message: "provider timeout" });
    const { calls } = serve({
      runs: [failed],
      post: (url) => url.endsWith("/retry") ? json({ ...failed, run_id: "run-retry", status: "QUEUED", finished_at: null, error_message: null }, 202) : undefined,
      extra: (url) => url.includes("/v1/admin/sync-runs/history") ? json({
        items: [{ ...failed, retryable: true }], page_size: 25, total: 26,
        next_cursor: url.includes("cursor=") ? null : "next-page", observed_at: "2026-09-30T10:00:00Z",
      }) : undefined,
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const log = within((await screen.findByRole("heading", { name: "Recent operations" })).closest("section")!);
    expect(await log.findByText("1–1 of 26")).toBeInTheDocument();
    fireEvent.click(log.getByRole("button", { name: "Older" }));
    await waitFor(() => expect(calls.some((call) => call.url.includes("history?page_size=25&cursor=next-page"))).toBe(true));
    fireEvent.change(log.getByLabelText("Status"), { target: { value: "FAILED" } });
    await waitFor(() => expect(calls.some((call) => call.url.includes("status=FAILED") && !call.url.includes("cursor="))).toBe(true));
    fireEvent.click(await log.findByRole("button", { name: /^Retry PitchAPI fixtures and scores/ }));
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/v1/admin/sync-runs/run-failed/retry"))).toBe(true));
  });

  it("stops an active run and keeps advanced operations collapsed but available", async () => {
    const active = run("run-active", "MVP_SYNC", "RUNNING");
    const { calls } = serve({
      runs: [active],
      post: (url) => url.endsWith("/stop") ? json({ ...active, status: "CANCELLED", finished_at: "2026-09-30T10:02:00Z", error_message: "stopped by operator" }) : json(run("full", "ALL_DATA", "QUEUED"), 202),
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    fireEvent.click(await screen.findByRole("button", { name: "Stop API-Football fixtures" }));
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/v1/admin/sync-runs/run-active/stop"))).toBe(true));
    const advanced = screen.getByText("Advanced operations").closest("details")!;
    expect(advanced).not.toHaveAttribute("open");
    for (const name of ["Run full sync", "Sync API-Football", "Refresh forecasts", "Collect predictions", "Sync OpenFootball", "Sync Football-Data.co.uk", "Run historical backfill", "Acquire FotMob history", "Acquire PitchAPI history"]) {
      expect(within(advanced).getByRole("button", { name, hidden: true })).toBeInTheDocument();
    }
  });

  it("shows the latest scheduled Soccerway enrichment alongside a manual run", async () => {
    serve({ runs: [
      run("manual", "SOCCERWAY_BACKFILL", "FAILED", { requested_date: "2026-09-30", parameters: { soccerway_manual: true } }),
      run("background", "SOCCERWAY_BACKFILL", "SUCCEEDED", { summary: {
        rich_details: { requests: 5, fixtures_checked: 0, resources: { statistics: 1 },
          errors: { "RICH_FEED:player_statistics: Source feed request failed": 1 }, findings: { MF_NORM_STATISTIC_UNSUPPORTED: 3 } },
      } }),
    ] });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    fireEvent.click(screen.getByText("Advanced operations", { exact: true }));
    expect((await screen.findByText("Enrichment requests")).nextElementSibling).toHaveTextContent("5");
    expect(screen.getByText("Completed fixture checks").nextElementSibling).toHaveTextContent("0");
    expect(screen.getByText("Match statistics published").nextElementSibling).toHaveTextContent("1");
    expect(screen.getByText(/^Succeeded · Full History$/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Enrichment failures (1)"));
    expect(screen.getByText("RICH_FEED:player_statistics: Source feed request failed (1)")).toBeVisible();
    fireEvent.click(screen.getByText("Normalization findings (3)"));
    expect(screen.getByText("MF_NORM_STATISTIC_UNSUPPORTED (3)")).toBeVisible();
  });

  it("sends the inclusive date range when collecting external predictions", async () => {
    const { calls } = serve({ post: () => json(run("collection", "EXTERNAL_PREDICTIONS", "QUEUED"), 202) });
    render(<DataSyncAdmin initialDate="2026-11-20" />);
    fireEvent.click(screen.getByText("Advanced operations", { exact: true }));
    fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-11-19" } });
    const button = screen.getByRole("button", { name: "Collect predictions" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);

    await waitFor(() => expect(calls.find((call) => call.url.endsWith("/v1/admin/sync/external-predictions"))?.init?.body)
      .toBe(JSON.stringify({ date: "2026-11-20", from_date: "2026-11-19" })));
  });

  it("shows extraction warnings, retained predictions and availability per source and date", async () => {
    serve({ history: [run("partial", "EXTERNAL_PREDICTIONS", "SUCCEEDED", { summary: {
      status: "COMPLETED_WITH_ERRORS", collected: 0, requested_date: "2026-11-20", successful_sources: 4, partial_sources: 1, failed_sources: 0,
      sources: [
        { source: "freesoccertips_eu", requested_date: "2026-11-20", status: "PARTIAL", attempted: true, parsed: 3, detected: 4,
          rejected: { "unsupported market or selection": 1 }, inserted: 0, existing: 3, captures: 3 },
        { source: "slybet", requested_date: "2026-11-19", status: "NO_DATE_PAGE", attempted: false, parsed: 0 },
      ],
    } })] });
    render(<DataSyncAdmin initialDate="2026-11-20" />);

    const details = await screen.findByText("Completed with warnings · No new predictions");
    fireEvent.click(details);
    const summary = within(details.closest("details")!);
    expect(summary.getByText("freesoccertips_eu · 2026-11-20", { exact: true, selector: "strong" })).toBeInTheDocument();
    expect(summary.getByText("4 detected · 3 accepted · 1 rejected · 0 new · 3 existing retained · 3 captures")).toBeInTheDocument();
    expect(summary.getByText("unsupported market or selection (1)")).toBeInTheDocument();
    expect(summary.getByRole("link", { name: /^Review source before retrying/ })).toHaveAttribute("href", "/admin/external-sources?manage=freesoccertips_eu&date=2026-11-20");
    expect(summary.getByText("slybet · 2026-11-19", { exact: true, selector: "strong" })).toBeInTheDocument();
    expect(summary.getByText("No page for this date")).toBeInTheDocument();
    expect(summary.getByText("Technical summary")).toBeInTheDocument();
  });

  it("distinguishes a normal zero-new run from persistence failures", async () => {
    serve({ history: [
      run("unchanged", "EXTERNAL_PREDICTIONS", "SUCCEEDED", { summary: {
        status: "COMPLETED", collected: 0, requested_date: "2026-11-20",
        sources: [{ source: "tips1960", status: "NO_PREDICTIONS", attempted: true, parsed: 0 }],
      } }),
      run("failed", "EXTERNAL_PREDICTIONS", "FAILED", { summary: { status: "FAILED", collected: 0, requested_date: "2026-11-20",
        sources: [{ source: "matchoutlook", status: "PERSISTENCE_FAILED", attempted: true, parsed: 6, persistence_failures: 6, error: "Source publication failed" }],
      }, error_message: "exit status 1" }),
    ] });
    render(<DataSyncAdmin initialDate="2026-11-20" />);

    fireEvent.click(await screen.findByText("No new predictions", { selector: "summary", exact: true }));
    expect(screen.getByText("No predictions available", { exact: true })).toBeInTheDocument();
    const details = screen.getByText("Collection failed", { selector: "summary", exact: true });
    fireEvent.click(details);
    const summary = within(details.closest("details")!);
    expect(summary.getByText("matchoutlook · 2026-11-20", { exact: true, selector: "strong" })).toBeInTheDocument();
    expect(summary.getByText("6 accepted · 6 persistence failures")).toBeInTheDocument();
    expect(summary.getByText("Source publication failed")).toBeInTheDocument();
    expect(summary.getByRole("link", { name: /^Review source and retry/ })).toBeInTheDocument();
  });

  it("rejects malformed coverage instead of showing misleading zeroes", async () => {
    serve({ status: json({ runs: [], coverage: { ...coverage, eligible_history: null } }) });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    expect(await screen.findByText(/eligible_history/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry status" })).toBeInTheDocument();
  });
});

function json(value: object, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}
