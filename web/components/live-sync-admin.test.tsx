import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LiveSyncAdmin } from "@/components/live-sync-admin";
import type { LiveSyncProviders } from "@/lib/contracts";
import { parseLiveSyncProviders } from "@/lib/contracts";

const providers: LiveSyncProviders = parseLiveSyncProviders({
  window: "24h", observed_at: "2026-11-16T07:20:00Z",
  configuration: { fotmob_enabled: true, pitchapi_enabled: false, operational_sync_interval: "1m0s" },
  providers: [
    {
      provider: "api_football", observations: null, associations: null,
      refresh: { tracked_resources: 90, last_attempt_at: "2026-11-16T07:16:28Z", last_success_at: "2026-11-16T07:16:28Z", next_attempt_at: null, failing_resources: 0, cooling_down: 0 },
      runs: { sync_type: "MVP_SYNC", succeeded: 1, failed: 0, cancelled: 0, active: 0, last_finished_at: "2026-11-16T00:54:46Z", last_succeeded_at: "2026-11-16T00:54:46Z" },
      quota: { window_date: "2026-11-16", requests_used: 80, remaining_requests: 20, exhausted: false, deferred_until: null },
      recovery: { PROVIDER_UNAVAILABLE: 726, PROVIDER_RATE_LIMITED: 78 },
    },
    {
      provider: "fotmob", associations: { AUTO_ACCEPTED: 1656, CONTRADICTORY: 2755, REVIEW_REQUIRED: 56212 },
      refresh: { tracked_resources: 8243, last_attempt_at: "2026-11-16T07:20:06Z", last_success_at: "2026-11-16T07:20:06Z", next_attempt_at: "2026-11-16T07:21:49Z", failing_resources: 19, cooling_down: 19 },
      observations: { last_new_observation_at: "2026-11-16T07:15:34Z", last_fetched_at: "2026-11-16T07:19:53Z", new_observations: 2963, fixtures_seen: 3201, unmatched_fixtures: 694, match_state_changes: 598 },
      runs: { sync_type: "FOTMOB_SYNC", succeeded: 192, failed: 15, cancelled: 19, active: 1, last_finished_at: null, last_succeeded_at: null },
      quota: { window_date: "2026-11-16", requests_used: 1515, remaining_requests: null, exhausted: false, deferred_until: null },
      recovery: { NOT_RETURNED: 29, IDENTITY_UNRESOLVED: 14 },
    },
    {
      provider: "pitchapi", associations: {}, observations: { last_new_observation_at: null, last_fetched_at: null, new_observations: 0, fixtures_seen: 0, unmatched_fixtures: 0, match_state_changes: 0 },
      refresh: null, quota: null, recovery: {},
      runs: { sync_type: "PITCHAPI_SYNC", succeeded: 0, failed: 0, cancelled: 0, active: 0, last_finished_at: null, last_succeeded_at: null },
    },
  ],
});
const status = { runs: [], coverage: { eligible_history: 1, excluded_history: 0, provisional_fixtures: 0, verified_provider_matches: 0, identity_conflicts: 0, historical_matches: 1, competitions_with_history: 1, teams_with_10_matches: 1, teams_below_10_matches: 0, scheduled_fixtures: 0, forecast_available: 0, not_enough_history: 0, mapping_failures: 0, source_conflicts: 0, missing_live_scores: 0, fotmob_mapped: 0, fotmob_unmapped: 0, pitchapi_mapped: 0, pitchapi_unmapped: 0, fotmob_history: 0, pitchapi_history: 0, api_football_requests_used: 0, api_football_remaining: -1, api_football_exhausted: false }, provider_configuration: { fotmob_enabled: true, pitchapi_enabled: false, operational_sync_interval: "1m0s" } };

function serve(providerResponse?: (url: string) => Response | Promise<Response>) {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    if (init?.method === "POST") return json({ run_id: "new", sync_type: "FOTMOB_SYNC", status: "QUEUED", requested_at: "2026-11-16T07:21:00Z", started_at: null, finished_at: null, requested_date: "2026-11-16", parameters: {}, summary: {}, error_message: null, log_path: null }, 202);
    if (url.includes("/v1/admin/live-sync/providers")) return providerResponse?.(url) ?? json({ ...providers, window: new URL(url).searchParams.get("window") });
    if (url.includes("/v1/admin/sync-runs/history")) return json({ items: [], page_size: 25, total: 0, next_cursor: null, observed_at: "2026-11-16T07:20:00Z" });
    if (url.includes("/v1/admin/sync-runs")) return json(status);
    return json({ error: "unexpected" }, 500);
  }));
  return calls;
}

describe("LiveSyncAdmin", () => {
  it("reports SoccerVital's daily post-match cycle", () => {
    serve();
    const soccervital = {
      provider: "soccervital", associations: {}, observations: null, refresh: null, quota: null, recovery: {},
      runs: { sync_type: "SOCCERVITAL_LIVE", succeeded: 9, failed: 0, cancelled: 0, active: 0, last_finished_at: null, last_succeeded_at: null },
      post_match: { last_succeeded_at: "2026-12-13T02:58:00Z", last_matchday: "2026-12-12", last_run: {
        status: "SUCCEEDED", finished_at: "2026-12-13T02:58:00Z", error_message: null, stopped: null, competitions_examined: 153,
        matches_discovered: 471, matches_processed: 468, matches_incomplete: 2, matches_failed: 1, events_stored: 2100, statistics_stored: 0, backlog: 3, expired_matches: 0 } },
    };
    render(<LiveSyncAdmin initial={parseLiveSyncProviders({ ...providers, providers: [soccervital] })} initialDate="2026-12-13" />);
    const card = screen.getByRole("region", { name: "SoccerVital" });
    expect(within(card).getByText("2026-12-12")).toBeVisible();
    expect(within(card).getByText("471 · 468")).toBeVisible();
    expect(within(card).getByText("3 · 0")).toBeVisible();
  });

  it("distinguishes returned, persisted, linked, shadowed, and empty SoccerVital events", () => {
    serve();
    const soccervital = {
      provider: "soccervital", associations: {}, observations: null, refresh: null, quota: null, recovery: {},
      runs: { sync_type: "SOCCERVITAL_LIVE", succeeded: 12, failed: 1, cancelled: 2, active: 0, last_finished_at: null, last_succeeded_at: null },
      events: {
        last_event_fetch_at: "2026-12-18T20:51:00Z",
        matches_with_events: 1204,
        matches_empty: 305,
        total_events: 13634,
        linked_matches: 381,
        unlinked_matches: 1128,
        awaiting_review_matches: 538,
        awaiting_repair_matches: 583,
        served_matches: 332,
        shadowed_matches: 39,
        recent_failed_runs: 1,
        recent_cancelled_runs: 2,
        live_health_status: "HEALTHY",
      },
    };
    render(<LiveSyncAdmin initial={parseLiveSyncProviders({ ...providers, providers: [soccervital] })} initialDate="2026-12-18" />);
    const card = within(screen.getByRole("region", { name: "SoccerVital" }));
    expect(card.getByText("1,204 with events · 305 empty (not an error)")).toBeVisible();
    expect(card.getByText("13,634")).toBeVisible();
    expect(card.getByText("381 linked · 1,128 unlinked")).toBeVisible();
    expect(card.getByText("538 awaiting review · 583 awaiting repair")).toBeVisible();
    expect(card.getByText("332 served · 39 shadowed by higher-priority provider")).toBeVisible();
    expect(card.getByText("1 · 2")).toBeVisible();
  });

  it("parses and renders a BTFScores provider card", () => {
    serve();
    const btfscores = {
      provider: "btfscores", associations: {}, observations: null, refresh: null, quota: null, recovery: {},
      runs: { sync_type: "BTFSCORES_LIVE", succeeded: 4, failed: 0, cancelled: 0, active: 0, last_finished_at: null, last_succeeded_at: null },
    };
    const initial = parseLiveSyncProviders({
      ...providers,
      configuration: { ...providers.configuration, btfscores_enabled: true },
      providers: [btfscores],
    });
    render(<LiveSyncAdmin initial={initial} initialDate="2026-12-16" />);
    const card = screen.getByRole("region", { name: "BTFScores" });
    expect(within(card).getByText("Enabled")).toBeVisible();
    expect(within(card).getByText("0 · 4 · 0")).toBeVisible();
  });

  afterEach(() => vi.unstubAllGlobals());

  it("shows each provider's activity with unknown metrics as unknown, not zero", () => {
    serve();
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    const apiFootball = within(screen.getByRole("heading", { name: "API-Football" }).closest("section")!);
    expect(apiFootball.getByText("Fixtures checked").nextElementSibling).toHaveTextContent("Unknown");
    expect(apiFootball.getByText("Latest new match data").nextElementSibling).toHaveTextContent("Not recorded");
    expect(apiFootball.getByText("Requests today").nextElementSibling).toHaveTextContent("80 used · 20 left");
    fireEvent.click(apiFootball.getByText(/Open result recovery · 804 fixtures/));
    expect(apiFootball.getByText("No supported result source available: 726")).toBeInTheDocument();

    const fotmob = within(screen.getByRole("heading", { name: "FotMob" }).closest("section")!);
    expect(fotmob.getByText("Running")).toBeInTheDocument();
    expect(fotmob.getByText("New verified associations").nextElementSibling).toHaveTextContent("1,656");
    expect(fotmob.getByText("Unmatched fixtures").nextElementSibling).toHaveTextContent("694");
    expect(fotmob.getByText("Requests today").nextElementSibling).toHaveTextContent("1,515 used · remaining unknown");

    const pitch = within(screen.getByRole("heading", { name: "PitchAPI" }).closest("section")!);
    expect(pitch.getByText("Disabled")).toBeInTheDocument();
    expect(pitch.getByText("Requests today").nextElementSibling).toHaveTextContent("Unknown");
  });

  it("separates score event publication timing and pending backlog", () => {
    serve();
    const initial = parseLiveSyncProviders({
      ...providers,
      delivery: { sample_limit: 5000, publications: 2, clock_skew: 1, p50_seconds: 0.12,
        p95_seconds: 0.4, max_seconds: 0.44, pending: 1, oldest_pending_seconds: 27 },
    });
    render(<LiveSyncAdmin initial={initial} initialDate="2026-11-16" />);
    const delivery = within(screen.getByRole("region", { name: "Score event delivery" }));
    expect(delivery.getByText("Recorded to published").nextElementSibling).toHaveTextContent("p95 0.4s");
    expect(delivery.getByText("Pending publication").nextElementSibling).toHaveTextContent("1");
    expect(delivery.getByText("Oldest pending event").nextElementSibling).toHaveTextContent("27s");
    expect(delivery.getByText("Timings excluded for clock skew").nextElementSibling).toHaveTextContent("1");
  });

  it("shows the latest Soccerway discovery outcomes and links to fixture evidence", () => {
    serve();
    const provider = providers.providers[0];
    const view = parseLiveSyncProviders({
      ...providers,
      providers: [{ ...provider, provider: "soccerway", fixture_discovery: { NO_VERIFIED_CANDIDATE: 2, MAPPED: 1 } }],
    });
    render(<LiveSyncAdmin initial={view} initialDate="2026-11-16" />);
    const soccerway = within(screen.getByRole("heading", { name: "Soccerway" }).closest("section")!);

    fireEvent.click(soccerway.getByText("Soccerway fixture discovery"));
    expect(soccerway.getByText("No verified candidate · 2")).toBeInTheDocument();
    expect(soccerway.getByRole("link", { name: "Open Soccerway fixture diagnostics" })).toHaveAttribute(
      "href", "/admin/resolution?tab=fixtures&provider=soccerway&kind=fixture_discovery"
    );
  });

  it("shows the PitchAPI live polling switch and its snapshot outcomes", () => {
    serve();
    const pitchapi = providers.providers.find((item) => item.provider === "pitchapi")!;
    const live = parseLiveSyncProviders({
      ...providers,
      configuration: { ...providers.configuration, pitchapi_enabled: true, pitchapi_live_enabled: true },
      providers: [{ ...pitchapi, live_snapshots: { runs: 3, requests: 12, successful: 11, accepted: 9, refused: 2, canonical_updates: 4, rate_limited: 1, failed: 1, stale_snapshots: 2, max_snapshot_age_seconds: 41, skipped_fotmob_fresh: 30, fallback_polls: 12 } }],
    });
    render(<LiveSyncAdmin initial={live} initialDate="2026-11-16" />);
    const pitch = within(screen.getByRole("heading", { name: "PitchAPI" }).closest("section")!);
    expect(pitch.getByText("Live snapshot polling").nextElementSibling).toHaveTextContent("On");
    expect(pitch.getByText("Live snapshots accepted · refused").nextElementSibling).toHaveTextContent("9 · 2 of 12 requests · 1 rate limited · 2 stale · oldest 41s · 12 fallback polls · 30 left to FotMob or Soccerway");
  });

  it("shows Soccerway live sessions and the live states held for review", () => {
    serve();
    const pitchapi = providers.providers.find((item) => item.provider === "pitchapi")!;
    const live = parseLiveSyncProviders({
      ...providers,
      configuration: { ...providers.configuration, soccerway_live_enabled: true },
      providers: [{
        ...pitchapi, provider: "soccerway", runs: { ...pitchapi.runs, sync_type: "SOCCERWAY_LIVE", active: 1 },
        live_sessions: { sessions: 2, session_seconds: 6600, change_requests: 380, failed_requests: 20, listing_rereads: 1, canonical_updates: 41, max_covered_fixtures: 12, max_discovery_candidates: 5, newly_mapped: 3, change_lag_p50_seconds: 9.4, change_lag_p95_seconds: 15 },
        live_reliability: { handoffs: 2, handoff_p50_seconds: 4.2, handoff_p95_seconds: 6.1, handoff_max_seconds: 6.4, ends: { TARGETS_NOT_LISTED: 1 } },
        discrepancies: { open: 1, score_conflicts: 2, contradicted_finals: 1, last_detected_at: "2026-11-16T07:10:00Z" },
      }],
    });
    render(<LiveSyncAdmin initial={live} initialDate="2026-11-16" />);
    const soccerway = within(screen.getByRole("heading", { name: "Soccerway" }).closest("section")!);
    expect(soccerway.getByText("Live score synchronization").nextElementSibling).toHaveTextContent("Enabled");
    expect(soccerway.getByText("Automatic historical backfill").nextElementSibling).toHaveTextContent("Disabled");
    expect(soccerway.getByText("Manual historical backfill").nextElementSibling).toHaveTextContent("Enabled");
    expect(soccerway.getByText("Live sessions").nextElementSibling).toHaveTextContent("2 sessions · 110 min · 380 successful change polls · 20 failed requests · up to 12 fixtures covered · up to 5 unmapped fixtures checked · 3 new mappings · provider to fetch · median session p50 9s · highest session p95 15s · 41 score updates · 1 listing refresh");
    expect(soccerway.getByText("Session handoff latency").nextElementSibling).toHaveTextContent("2 handoffs · p50 4.2s · p95 6.1s · max 6.4s");
    expect(soccerway.getByText("Targets missing from listing").nextElementSibling).toHaveTextContent("1");
    expect(soccerway.getByText("Live states held for review").nextElementSibling).toHaveTextContent(/^1 open · 2 score conflicts · 1 contradicted finals · last /);
  });

  it("reports PitchAPI live polling as off when an older API omits the switch", () => {
    serve();
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    const pitch = within(screen.getByRole("heading", { name: "PitchAPI" }).closest("section")!);
    expect(pitch.getByText("Live snapshot polling").nextElementSibling).toHaveTextContent("Off");
    expect(pitch.getByText("Live snapshots accepted · refused").nextElementSibling).toHaveTextContent("None in this window");
  });

  it("changes the monitoring window through the backend and offers manual refresh", async () => {
    const calls = serve();
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    fireEvent.change(screen.getByLabelText("Monitoring window"), { target: { value: "7d" } });
    await waitFor(() => expect(calls.some((call) => call.url.includes("/v1/admin/live-sync/providers?window=7d"))).toBe(true));
    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh providers" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Refresh providers" }));
    await waitFor(() => expect(calls.filter((call) => call.url.includes("/v1/admin/live-sync/providers")).length).toBeGreaterThanOrEqual(2));
  });

  it("coalesces refreshes while the same monitoring window is loading", async () => {
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => { resolve = done; });
    const respond = vi.fn().mockReturnValueOnce(pending).mockImplementation(() => json(providers));
    serve(respond);
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    const refresh = screen.getByRole("button", { name: /^Refresh$/ });

    fireEvent.click(refresh);
    fireEvent.click(refresh);
    fireEvent.click(refresh);
    expect(respond).toHaveBeenCalledTimes(1);
    await act(async () => resolve(json(providers)));
    await waitFor(() => expect(respond).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh providers" })).toBeEnabled());
  });

  it("aborts a superseded window and keeps the last selected result", async () => {
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => { resolve = done; });
    const calls = serve((url) => url.endsWith("window=7d")
      ? pending : json({ ...providers, window: "30d" }));
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    const selection = screen.getByLabelText("Monitoring window");

    fireEvent.change(selection, { target: { value: "7d" } });
    const first = calls.find((call) => call.url.endsWith("window=7d"));
    fireEvent.change(selection, { target: { value: "30d" } });
    expect(first?.init?.signal?.aborted).toBe(true);
    await waitFor(() => expect(selection).toHaveValue("30d"));
    await act(async () => resolve(json({ ...providers, window: "7d" })));
    expect(selection).toHaveValue("30d");
  });

  it("reads provider operations from the shared backend history", async () => {
    const calls = serve();
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    const log = within(screen.getByRole("heading", { name: "Provider operations" }).closest("section")!);
    expect(await log.findByText("No operations recorded yet.")).toBeInTheDocument();
    expect(calls.some((call) => call.url.includes("type=FOTMOB_SYNC%2CPITCHAPI_SYNC%2CSOCCERWAY_LIVE%2CSOCCERVITAL_LIVE%2CBTFSCORES_LIVE%2CMVP_SYNC%2CRESULT_RECOVERY%2CSOCCERWAY_BACKFILL"))).toBe(true);
    fireEvent.change(log.getByLabelText("Operation"), { target: { value: "FOTMOB_SYNC" } });
    await waitFor(() => expect(calls.some((call) => call.url.includes("type=FOTMOB_SYNC&") || call.url.endsWith("type=FOTMOB_SYNC"))).toBe(true));
  });

  it("keeps manual provider fetches as an advanced action that respects configuration", async () => {
    const calls = serve();
    render(<LiveSyncAdmin initial={providers} initialDate="2026-11-16" />);
    fireEvent.click(screen.getByText("Advanced: fetch a provider now"));
    const fetch = await screen.findByRole("button", { name: "Fetch FotMob" });
    await waitFor(() => expect(fetch).toBeEnabled());
    expect(screen.getByRole("button", { name: "Fetch PitchAPI (disabled)" })).toBeDisabled();
    fireEvent.click(fetch);
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/v1/admin/sync/fotmob") && call.init?.method === "POST")).toBe(true));
  });

  it("does not render relocated provider coverage or integrity panels and links to the dedicated page", () => {
    serve();
    render(<LiveSyncAdmin initial={providers} initialDate="2026-12-09" />);
    expect(screen.queryByRole("heading", { name: "Provider Coverage Integrity Center" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Provider matchday coverage" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Soccerway integrity" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Provider Coverage & Integrity" })).toHaveAttribute("href", "/admin/provider-coverage");
  });
});

function json(value: object, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}
