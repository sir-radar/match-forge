import { expect, test, type Page } from "@playwright/test";

// Same-workload browser request count, recorded as the P04 baseline at 318948c
// (fixtures 3.0, Data Sync 21.4, performance 0.9 data requests per minute).
// Ten simulated minutes on a visible tab: the fixture page with one live and one
// upcoming match (live match expanded), the Data Sync page with one running job,
// and the performance page. With no committed change, only the fixture page's
// live safety snapshot is requested.
// The event stream runs through the real Next bridge to the mock API.
const competition = { id: "31ba91ba-d228-41f7-b5fd-dd9222aa95dc", name: "Premier League", country: "England", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false }, availability_status: "FORECAST_AVAILABLE", sources: { fixtures: ["api_football"] } };
const team = (id: string, name: string) => ({ id, name, crest_url: null });
const base = { home_score: null, away_score: null, venue: "Emirates Stadium", round: "Round 6", forecast_availability: "NOT_ENOUGH_HISTORY", forecast: null };
const live = { ...base, id: "1f3ce86e-743f-49b7-a957-4725495329b1", kickoff_at: new Date(Date.now() - 30 * 60_000).toISOString(), status: "LIVE", lifecycle_state: "LIVE", home_score: 0, away_score: 0, match_minute: 30, home: team("bed584cb-1830-42a2-904b-dbf97c526a62", "Arsenal"), away: team("780bd040-4ad6-4e40-af03-b2fe9f52e140", "Chelsea") };
const upcoming = { ...base, id: "2f3ce86e-743f-49b7-a957-4725495329b2", kickoff_at: new Date(Date.now() + 3 * 3600_000).toISOString(), status: "SCHEDULED", lifecycle_state: "UPCOMING", home: team("ced584cb-1830-42a2-904b-dbf97c526a63", "Leeds"), away: team("880bd040-4ad6-4e40-af03-b2fe9f52e141", "Everton") };
const running = { run_id: "00000000-0000-4000-8000-0000000000bb", sync_type: "FOTMOB_SYNC", status: "RUNNING", requested_at: new Date().toISOString(), started_at: new Date().toISOString(), finished_at: null, requested_date: null, parameters: {}, summary: {}, error_message: null, log_path: null };
const coverage = Object.fromEntries(["eligible_history","excluded_history","provisional_fixtures","verified_provider_matches","identity_conflicts","historical_matches","competitions_with_history","teams_with_10_matches","teams_below_10_matches","scheduled_fixtures","forecast_available","not_enough_history","mapping_failures","source_conflicts","forecast_refresh_pending","forecast_refresh_complete","missing_live_scores","fotmob_mapped","fotmob_unmapped","pitchapi_mapped","pitchapi_unmapped","fotmob_history","pitchapi_history","api_football_requests_used","api_football_remaining"].map((key) => [key, 0]));

function dataRequest(url: string) {
  return url.startsWith("http://127.0.0.1:8080/") || url.includes("/admin/api/");
}

async function countRequests(page: Page, open: () => Promise<void>) {
  let count = 0, streams = 0;
  const urls: string[] = [];
  page.on("request", (request) => {
    if (dataRequest(request.url())) { count++; urls.push(new URL(request.url()).pathname); }
    if (request.url().includes("/api/events?")) streams++;
  });
  await page.clock.install();
  await open();
  await expect.poll(() => streams).toBeGreaterThan(0);
  // Load-time reloads (for example the audit log's coalesced reload after the
  // client status read) can land after the stream connects; count them as
  // initial once no data request has arrived for 1.5 s.
  let last = -1;
  await expect.poll(() => { const settled = count === last; last = count; return settled; }, { intervals: [1_500], timeout: 15_000 }).toBe(true);
  const initial = count;
  await page.clock.runFor(10 * 60_000);
  return { initial, recurringPerMinute: (count - initial) / 10, streamRequests: streams, recurring: urls.slice(initial) };
}

test.beforeEach(async ({ page }) => {
  await page.route("http://127.0.0.1:8080/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/v1/competitions") return route.fulfill({ json: { competitions: [competition] } });
    if (url.pathname === "/v1/fixtures") return route.fulfill({ json: { date: url.searchParams.get("date"), checkpoint: `v1;fixtures:${url.searchParams.get("date")}=0`, groups: [{ competition, fixtures: [live, upcoming] }] } });
    if (url.pathname.endsWith("/live")) return route.fulfill({ json: { fixture_id: live.id, status: "LIVE", home_score: 0, away_score: 0, events: [], statistics: [] } });
    if (url.pathname.endsWith("/context")) return route.fulfill({ status: 404, json: { error: "not found" } });
    if (url.pathname === "/v1/admin/sync-runs") return route.fulfill({ json: { checkpoint: "v1;admin:sync=0", runs: [running], coverage: { ...coverage, api_football_exhausted: false }, provider_configuration: { fotmob_enabled: true, pitchapi_enabled: false, operational_sync_interval: "30s" } } });
    if (url.pathname.startsWith("/v1/admin/sync-runs/")) return route.fulfill({ json: running });
    if (url.pathname === "/v1/performance") return route.fulfill({ json: { checkpoint: "v1;reports=0", performance: [], pagination: { page: 1, page_size: 20, total_items: 0, total_pages: 0 } } });
    return route.fulfill({ status: 404, json: { error: "not found" } });
  });
});

const workloads: Record<string, (page: Page) => Promise<void>> = {
  fixtures: async (page) => {
    await page.goto("/");
    await page.getByRole("button", { name: /Arsenal.*Chelsea/ }).click();
    await expect(page.getByRole("tab", { name: "Live Match" })).toBeVisible();
  },
  sync: async (page) => {
    await page.goto("/admin/data-sync");
    await expect(page.getByRole("heading", { name: "Data Sync", exact: true })).toBeVisible();
  },
  performance: async (page) => {
    await page.goto("/performance");
    await expect(page.getByRole("heading", { name: "League-level performance" })).toBeVisible();
  },
};

for (const [name, open] of Object.entries(workloads)) {
  test(`records recurring browser API requests for the ${name} workload`, async ({ page }, info) => {
    test.skip(info.project.name !== "desktop", "one measurement per workload");
    const { recurring, ...measured } = await countRequests(page, () => open(page));
    info.annotations.push({ type: "requests", description: JSON.stringify(measured) });
    console.log(`P04_REQUESTS ${name} ${JSON.stringify(measured)}`);
    if (name !== "fixtures") return expect(recurring).toEqual([]);
    // A visible live fixture keeps the documented low-frequency safety snapshot
    // (docs/frontend/api-requirements.md): the day's fixtures plus the open
    // fixture's details, at most once per 30 s whether or not the stream is live.
    const snapshot = ["/v1/fixtures", `/v1/fixtures/${live.id}/context`, `/v1/fixtures/${live.id}/live`];
    expect(recurring.filter((path) => !snapshot.includes(path))).toEqual([]);
    expect(recurring.filter((path) => path === "/v1/fixtures").length).toBeLessThanOrEqual(10 * 60 / 30);
  });
}
