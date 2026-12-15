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

  it("lists what needs attention with a link to act on it", async () => {
    serve({ runs: [run("recovery", "RESULT_RECOVERY", "SUCCEEDED", { summary: { overdue: 7, runnable: 2, recovered: 1, identity_pending: 3 } })] });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const attention = within((await screen.findByRole("heading", { name: "Needs attention" })).closest("section")!);
    expect(await attention.findByText("Check results for 7 overdue fixtures.")).toBeInTheDocument();
    expect(attention.getByRole("link", { name: "Retry unresolved results" })).toHaveAttribute("href", "#result-recovery-title");
    expect(attention.getByRole("link", { name: "Open Resolution Center" })).toHaveAttribute("href", "/admin/resolution");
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

  it("leaves settlement actions on External Predictions", async () => {
    const { calls } = serve({});
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    await screen.findByRole("heading", { name: "Result recovery" });
    expect(screen.queryByRole("button", { name: "Settle Predictions" })).toBeNull();
    expect(calls.some((call) => call.url.includes("/external-settlement/preview"))).toBe(false);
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
    const stop = await screen.findByRole("button", { name: /^Stop API-Football fixtures/ });
    const log = within(screen.getByRole("region", { name: "Recent operations" }));
    expect(log.getByRole("button", { name: /^Stop / })).toBe(stop);
    fireEvent.click(stop);
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/v1/admin/sync-runs/run-active/stop"))).toBe(true));
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Stop / })).not.toBeInTheDocument());
    const advanced = screen.getByText("Advanced operations").closest("details")!;
    expect(advanced).not.toHaveAttribute("open");
    expect(within(advanced).queryByRole("button", { name: /full sync/i, hidden: true })).toBeNull();
    for (const name of ["Sync API-Football", "Refresh forecasts", "Collect predictions", "Sync OpenFootball", "Sync Football-Data.co.uk", "Run historical backfill", "Acquire FotMob history", "Acquire PitchAPI history"]) {
      expect(within(advanced).getByRole("button", { name, hidden: true })).toBeInTheDocument();
    }
  });

  it("lists each active run once, first, and marks it stopped before the log reloads", async () => {
    const active = run("listed", "MVP_SYNC", "RUNNING");
    const unlisted = run("long", "ALL_DATA", "RUNNING", { requested_at: "2026-09-29T10:00:00Z", summary: { current_phase: "Predictions" } });
    const scheduled = run("scheduled", "SOCCERWAY_BACKFILL", "RUNNING", { requested_at: "2026-09-28T10:00:00Z" });
    const stopped = { ...active, status: "CANCELLED", finished_at: "2026-09-30T10:02:00Z" };
    let served: object[] = [active, unlisted, scheduled];
    serve({
      runs: served, history: [run("done", "FOTMOB_SYNC", "SUCCEEDED"), active],
      extra: (url) => url.endsWith("/v1/admin/sync-runs") ? json({ runs: served, coverage, provider_configuration: config }) : undefined,
      post: () => { served = [stopped, unlisted, scheduled]; return json(stopped); },
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const log = within(await screen.findByRole("region", { name: "Recent operations" }));
    const names = () => log.getAllByRole("rowheader").map((cell) => cell.textContent);
    await waitFor(() => expect(names()).toEqual(["API-Football fixtures", "Full data sync", "Soccerway historical backfill", "FotMob fixtures and scores"]));
    expect(log.getByText("Predictions", { selector: "summary" })).toBeInTheDocument();
    expect(log.queryByRole("button", { name: /^Stop Soccerway/ })).not.toBeInTheDocument();
    fireEvent.click(log.getByRole("button", { name: /^Stop API-Football fixtures/ }));
    expect(await log.findByText("Stopped", { selector: ".run-status" })).toBeInTheDocument();
    expect(log.queryByRole("button", { name: /^Stop API-Football fixtures/ })).not.toBeInTheDocument();
    expect(log.getByRole("button", { name: /^Stop Full data sync/ })).toBeEnabled();
  });

  it("shows a failed stop beside the operations and keeps the control", async () => {
    serve({ runs: [run("run-active", "MVP_SYNC", "RUNNING")], post: () => json({ error: "sync run could not be stopped" }, 409) });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const log = within(await screen.findByRole("region", { name: "Recent operations" }));
    fireEvent.click(await log.findByRole("button", { name: /^Stop API-Football fixtures/ }));
    expect(await log.findByRole("alert")).toHaveTextContent("API-Football fixtures request failedsync run could not be stopped");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    await waitFor(() => expect(log.getByRole("button", { name: /^Stop API-Football fixtures/ })).toBeEnabled());
  });

  it("shows a full sync's stages, provider outcomes and overall result", async () => {
    const step = (name: string, label: string, status: string, extra: object = {}) => ({ name, label, status, duration_seconds: 90, ...extra });
    const stage = (label: string, status: string, steps: object[] = []) => ({
      name: label, label, status, steps,
      started_at: status === "PENDING" ? null : "2026-09-30T10:00:01Z", finished_at: ["PENDING", "RUNNING"].includes(status) ? null : "2026-09-30T10:05:00Z",
    });
    const providers = stage("Other providers", "PARTIAL", [
      step("soccervital", "SoccerVital", "SUCCEEDED"), step("pitchapi", "PitchAPI", "FAILED", { detail: "PitchAPI 503" }),
    ]);
    serve({
      runs: [run("now", "ALL_DATA", "RUNNING", { summary: { pipeline: { outcome: "RUNNING", stages: [
        providers, stage("External predictions", "RUNNING", [step("external", "External predictions", "RUNNING", { duration_seconds: null })]),
        stage("FotMob", "RUNNING", [step("fotmob", "FotMob", "RETRYING", {
          attempts: 2, detail: "statement timeout", next_retry_at: "2026-09-30T10:20:00Z", last_succeeded_at: "2026-09-29T10:00:00Z",
        })]), stage("Late", "PENDING", [step("late", "Late predictions", "PENDING", { duration_seconds: null })]),
      ] } } })],
      history: [run("before", "ALL_DATA", "FAILED", { error_message: "one or more operations failed", summary: { pipeline: { outcome: "PARTIAL", stages: [providers] } } })],
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const [active, finished] = await screen.findAllByRole("list", { name: "Full sync stages", hidden: true });
    expect(active.querySelector("[aria-current=step]")).toHaveTextContent("External predictions · Running");
    expect(active).toHaveTextContent(/FotMob · Retrying · 90s · 2 attempts · statement timeout · next try .+ · last succeeded /);
    expect(active).toHaveTextContent("Late predictions · Queued");
    expect(screen.getAllByText("2 of 5 steps done").length).toBeGreaterThan(0);
    expect(active).toHaveTextContent("SoccerVital · Completed · 90s");
    expect(finished).toHaveTextContent("PitchAPI · Failed · 90s · PitchAPI 503");
    expect(screen.getByText("Partially completed", { selector: "summary" })).toBeInTheDocument();
  });

  it("shows the daily Full Sync, why each provider did not run, and retries one provider", async () => {
    const step = (name: string, status: string, extra: object = {}) => ({ name, label: name, status, duration_seconds: 60, attempts: 1, ...extra });
    const latest = run("full", "ALL_DATA", "FAILED", {
      parameters: { initiator: "FULL_SYNC_SCHEDULE" }, error_message: "one or more operations failed",
      summary: { pipeline: { outcome: "PARTIAL", stages: [{ name: "P", label: "Other providers", status: "PARTIAL", started_at: null, finished_at: null, steps: [
        step("FotMob", "SUCCEEDED", { sync_type: "FOTMOB_SYNC", records: { acquired: 1200, processed: 1100 }, started_at: "2026-09-30T00:00:00Z", finished_at: "2026-09-30T00:01:00Z" }),
        step("PitchAPI", "FAILED", { sync_type: "PITCHAPI_SYNC", detail: "PitchAPI 503" }),
        step("Soccerway", "FAILED", { sync_type: "SOCCERWAY_FIXTURES" }),
        step("OpenFootball", "SKIPPED", { sync_type: "OPENFOOTBALL", reason: "SUSPENDED" }),
        step("SoccerVital", "SKIPPED", { sync_type: "SOCCERVITAL_SYNC", reason: "DISABLED" }),
        step("Archive", "DEFERRED", { reason: "UNAVAILABLE" }),
      ] }] } },
    });
    const { calls } = serve({
      status: json({ runs: [run("live", "FOTMOB_SYNC", "RUNNING"), latest], coverage, provider_configuration: config,
        // 01:00 in Lagos is midnight UTC.
        full_sync_schedule: { enabled: true, timezone: "Africa/Lagos", next_run_at: "2026-10-01T00:00:00Z" },
        eligibility: { claims: [], operations: { SOCCERWAY_FIXTURES: { lanes: [], conflicts: [], eligible: false, queues: false, reason: "Soccerway is being read" } } } }),
      post: (url) => url.endsWith("/v1/admin/sync/all") ? json({ error: "another sync holds the lane" }, 409) : json(run("retry", "PITCHAPI_SYNC", "QUEUED"), 202),
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    const panel = within(await screen.findByRole("region", { name: "Full Sync" }));
    expect(await panel.findByText("Next scheduled run: 1 Oct, 01:00 Lagos time")).toBeInTheDocument();
    expect(panel.getByText("Latest run").nextElementSibling).toHaveTextContent("Partially completed");
    expect(panel.getByText("Started by").nextElementSibling).toHaveTextContent("Daily schedule");
    const stages = panel.getByRole("list", { name: "Full sync stages" });
    expect(stages).toHaveTextContent(/FotMob · Completed · 30 Sept? 2026, 01:00 to 30 Sept? 2026, 01:01 · 60s · 1,200 acquired, 1,100 processed/);
    expect(stages).toHaveTextContent("OpenFootball · Suspended");
    expect(stages).toHaveTextContent("SoccerVital · Disabled");
    expect(stages).toHaveTextContent("Archive · Provider unavailable");
    expect(within(stages).getAllByRole("button").map((item) => item.getAttribute("aria-label"))).toEqual(["Retry PitchAPI", "Retry Soccerway"]);
    expect(within(stages).getByRole("button", { name: "Retry Soccerway" })).toBeDisabled();
    fireEvent.click(within(stages).getByRole("button", { name: "Retry PitchAPI" }));
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/v1/admin/sync-runs/full/steps/PitchAPI/retry"))).toBe(true));
    const start = panel.getByRole("button", { name: "Run Full Sync" });
    await waitFor(() => expect(start).toBeEnabled());
    fireEvent.click(start);
    expect(await panel.findByRole("alert")).toHaveTextContent("another sync holds the lane");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
  });

  it("shows the latest scheduled Soccerway enrichment alongside a manual run", async () => {
    serve({
      status: json({
        provider_configuration: {
          ...config,
          soccerway_enabled: true, soccerway_live_enabled: true,
          soccerway_automatic_backfill_enabled: false, soccerway_manual_backfill_enabled: true,
        },
        coverage,
        runs: [
          run("queued", "SOCCERWAY_BACKFILL", "QUEUED", {
            requested_date: "2026-09-30",
            parameters: { soccerway_manual: true },
            queue_position: 1,
            queue_duration_seconds: 12,
            blocking_reason: "Waiting for SOCCERWAY_BACKFILL (prev1234, RUNNING) to release lane SOCCERWAY_BACKFILL.",
          }),
          run("manual", "SOCCERWAY_BACKFILL", "FAILED", { requested_date: "2026-09-30", parameters: { soccerway_manual: true } }),
          run("background", "SOCCERWAY_BACKFILL", "SUCCEEDED", { summary: {
            rich_details: { requests: 5, fixtures_checked: 0, resources: { statistics: 1 },
              errors: { "RICH_FEED:player_statistics: Source feed request failed": 1 }, findings: { MF_NORM_STATISTIC_UNSUPPORTED: 3 } },
          } }),
        ],
      }),
    });
    render(<DataSyncAdmin initialDate="2026-09-30" />);
    fireEvent.click(screen.getByText("Advanced operations", { exact: true }));
    expect((await screen.findByText("Automatic Soccerway backfill")).nextElementSibling).toHaveTextContent("Disabled");
    expect(screen.getByText("Manual Soccerway backfill").nextElementSibling).toHaveTextContent("Enabled");
    expect(screen.getByText("Live score synchronization").nextElementSibling).toHaveTextContent("Enabled");
    expect(screen.getByText(/Blocking reason: Waiting for SOCCERWAY_BACKFILL/)).toBeInTheDocument();
    expect(screen.getByText("Enrichment requests").nextElementSibling).toHaveTextContent("5");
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
