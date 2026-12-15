import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { screenshots } from "./screenshots";

const coverage = {
  eligible_history: 120000, excluded_history: 430, provisional_fixtures: 300,
  verified_provider_matches: 250, identity_conflicts: 12,
  historical_matches: 120430, competitions_with_history: 84, teams_with_10_matches: 930,
  teams_below_10_matches: 23, scheduled_fixtures: 22, forecast_available: 14,
  not_enough_history: 8, mapping_failures: 3, source_conflicts: 1,
  forecast_refresh_pending: 3, forecast_refresh_complete: 19,
  missing_live_scores: 2, fotmob_mapped: 420, fotmob_unmapped: 3,
  pitchapi_mapped: 215, pitchapi_unmapped: 7, fotmob_history: 310,
  pitchapi_history: 90, api_football_requests_used: 100,
  api_football_remaining: 0, api_football_exhausted: true,
};
const preview = { total: 1740, settled: 1431, voided: 3, eligible: 3, pending: 306, blocked: { FIXTURE_IDENTITY: 151, CONTEXTUAL_FIXTURE_PROVISIONAL: 63, MATCH_NOT_FINISHED: 45, QUALIFIED_SCORE_UNAVAILABLE: 25 } };

test.beforeEach(async ({ page }) => {
  const recent = new Date(Date.now() - 2 * 60_000).toISOString();
  const history = [
    run("old-1", "FOTMOB_SYNC", "SUCCEEDED", recent),
    run("old-2", "PITCHAPI_SYNC", "FAILED", recent, "worker lease expired; safe to retry"),
    run("old-3", "RESULT_RECOVERY", "SUCCEEDED", recent, null, { overdue: 687, runnable: 75, recovered: 4, identity_pending: 133 }),
    run("old-4", "EXTERNAL_PREDICTIONS", "SUCCEEDED", recent, null, {
      status: "COMPLETED_WITH_ERRORS", collected: 0, failed_sources: 0, requested_date: "2026-11-20",
      sources: [{ source: "freesoccertips_eu", requested_date: "2026-11-20", status: "PARTIAL", attempted: true, parsed: 3,
        detected: 4, rejected: { "unsupported market or selection": 1 }, inserted: 0, existing: 3, captures: 3 }],
    }),
  ];
  await page.route("http://127.0.0.1:8080/v1/admin/**", async (route) => {
    const url = route.request().url();
    if (route.request().method() === "POST") {
      const type = url.endsWith("/settle-external-predictions") ? "EXTERNAL_PREDICTION_SETTLEMENT" : "ALL_DATA";
      await route.fulfill({ status: 202, json: run("new-run", type, "QUEUED", recent) });
      return;
    }
    if (url.includes("/sync-runs/history")) {
      const cursor = new URL(url).searchParams.get("cursor");
      await route.fulfill({ json: { items: history.map((item) => ({ ...item, retryable: item.status === "FAILED" })), page_size: 25, total: 60, next_cursor: cursor ? null : "page-2", observed_at: recent } });
      return;
    }
    if (url.includes("/sync-runs/new-run")) { await route.fulfill({ json: run("new-run", "ALL_DATA", "RUNNING", recent) }); return; }
    if (url.includes("/external-settlement/preview")) { await route.fulfill({ json: preview }); return; }
    await route.fulfill({ json: { runs: history, coverage, provider_configuration: { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "1m0s" },
      full_sync_schedule: { enabled: true, timezone: "Africa/Lagos", next_run_at: "2026-11-21T00:00:00Z" } } });
  });
  await page.route("http://127.0.0.1:8080/v1/fixtures?**", (route) => route.fulfill({ json: { groups: [] } }));
});

test("data sync is concise, accessible and free of routine provider fetch controls", async ({ page }, info) => {
  await page.goto("/admin/data-sync");
  await expect(page.getByRole("heading", { name: "Data Sync", exact: true })).toBeVisible();
  await expect(page.getByText(/Automatic updates are running/)).toBeVisible();
  await expect(page.getByText("Next scheduled run: 21 Nov, 01:00 Lagos time")).toBeVisible();
  await expect(page.getByText("Check results for 687 overdue fixtures.")).toBeVisible();
  await expect(page.getByRole("link", { name: "View Live Sync" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Sync FotMob|Sync PitchAPI/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Settle Predictions", exact: true })).toHaveCount(0);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await screenshots(page, info, "data-sync");
});

test("a collection warning has keyboard-accessible evidence and a dated source link", async ({ page }, info) => {
  await page.goto("/admin/data-sync");
  const details = page.getByText("Completed with warnings · No new predictions", { exact: true });
  await details.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("unsupported market or selection (1)", { exact: true })).toBeVisible();
  await expect(page.getByText("4 detected · 3 accepted · 1 rejected · 0 new · 3 existing retained · 3 captures")).toBeVisible();
  const source = page.getByRole("link", { name: /^Review source before retrying/ });
  await expect(source).toHaveAttribute("href", "/admin/external-sources?manage=freesoccertips_eu&date=2026-11-20");
  if (info.project.name === "desktop") {
    await page.keyboard.press("Tab");
    await expect(source).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("region", { name: "Technical summary", exact: true })).toBeFocused();
  } else {
    await page.setViewportSize({ width: 320, height: 800 });
    await source.focus();
    await expect(source).toBeFocused();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  }
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("settlement and recovery run with minimal keyboard interaction", async ({ page }) => {
  const posts: { url: string; body: string | null }[] = [];
  const previews: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST") posts.push({ url: request.url(), body: request.postData() });
    if (request.url().includes("/external-settlement/preview")) previews.push(request.url());
  });
  await page.goto("/predictions", { waitUntil: "domcontentloaded" });
  const disclosure = page.locator("summary").filter({ hasText: /^Settle predictions$/ });
  await expect(disclosure).toBeVisible();
  await expect(page.getByRole("region", { name: "Prediction filters" })).toBeVisible();
  expect(previews).toHaveLength(0);
  expect(posts).toHaveLength(0);
  if (test.info().project.name === "desktop") await disclosure.press("Enter");
  else await disclosure.tap();
  const settle = page.getByRole("region", { name: "External prediction settlement" });
  // Counts load on the client, so they show only after hydration; a date typed
  // before then is dropped by the next state update.
  await expect(settle.getByRole("definition").first()).toBeVisible();
  await settle.getByLabel("From", { exact: true }).fill("2026-11-14");
  await settle.getByLabel("To", { exact: true }).fill("2026-11-16");
  await expect.poll(() => previews.some((url) => url.includes("from_date=2026-11-14") && url.includes("date=2026-11-16"))).toBe(true);
  await settle.getByRole("button", { name: "Settle Predictions" }).focus();
  await page.keyboard.press("Enter");
  await expect.poll(() => posts.find((post) => post.url.endsWith("/settle-external-predictions"))?.body).toBe(JSON.stringify({ from_date: "2026-11-14", date: "2026-11-16" }));
  expect((await new AxeBuilder({ page }).include("section[aria-labelledby=settlement-title]").analyze()).violations).toEqual([]);
  await page.goto("/admin/data-sync", { waitUntil: "domcontentloaded" });
  const recovery = page.getByRole("region", { name: "Result recovery" });
  await recovery.getByRole("button", { name: "Retry unresolved results" }).click();
  await expect.poll(() => posts.some((post) => post.url.endsWith("/sync/result-recovery"))).toBe(true);
});

test("the audit log pages through the backend and advanced operations stay collapsed", async ({ page }) => {
  const reads: string[] = [];
  page.on("request", (request) => { if (request.url().includes("/sync-runs/history")) reads.push(request.url()); });
  await page.goto("/admin/data-sync");
  const log = page.getByRole("region", { name: "Recent operations" });
  await expect(log.getByText("1–4 of 60")).toBeVisible();
  await log.getByRole("button", { name: "Older" }).click();
  await expect.poll(() => reads.some((url) => url.includes("cursor=page-2"))).toBe(true);
  await expect(log.getByText("26–29 of 60")).toBeVisible();
  await expect(log.getByRole("button", { name: /^Retry PitchAPI fixtures and scores/ })).toBeEnabled();
  const advanced = page.locator("summary").filter({ hasText: /^Advanced operations$/ });
  const disclosure = page.locator("details").filter({ has: advanced });
  const submit = page.getByRole("region", { name: "Full Sync" }).getByRole("button", { name: "Run Full Sync" });
  await expect(page.getByRole("button", { name: "Refresh forecasts" })).toBeHidden();
  await advanced.press("Enter");
  await expect(disclosure).toHaveAttribute("open", "");
  await expect(submit).toBeEnabled();
  const started = page.waitForResponse((response) => response.request().method() === "POST" && response.url().endsWith("/v1/admin/sync/all"));
  const refreshed = page.waitForResponse((response) => response.request().method() === "GET" && response.url().endsWith("/v1/admin/sync-runs/new-run"));
  await submit.press("Enter");
  expect((await started).status()).toBe(202);
  expect((await refreshed).ok()).toBe(true);
  // Running operations are controlled on the newest page of the log.
  await log.getByRole("button", { name: "Newer" }).click();
  const fullSync = log.getByRole("row").filter({ has: page.getByRole("button", { name: /^Stop Full data sync/ }) });
  await expect(log.getByRole("button", { name: /^Stop / })).toHaveCount(1);
  await expect(fullSync.getByText("Running", { exact: true })).toBeVisible();
});

test("data sync fits a 320px screen", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile-only assertion");
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/admin/data-sync");
  await expect(page.getByRole("heading", { name: "Recent operations" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});

function run(id: string, type: string, status: string, at: string, error: string | null = null, summary: object = {}) {
  return {
    run_id: id, sync_type: type, status, requested_at: at,
    started_at: status === "QUEUED" ? null : at,
    finished_at: ["SUCCEEDED", "FAILED"].includes(status) ? at : null,
    requested_date: null, parameters: {}, summary, error_message: error, log_path: null,
  };
}

test("queues a scoped or Full History Soccerway request and keeps independent controls usable", async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  const now = "2026-11-24T12:00:00Z";
  const background = run("background", "SOCCERWAY_BACKFILL", "RUNNING", now);
  const completed = run("enriched", "SOCCERWAY_BACKFILL", "SUCCEEDED", now, null, {
    rich_details: { requests: 5, fixtures_checked: 0, resources: { statistics: 1 },
      errors: { "RICH_FEED:player_statistics: Source feed request failed": 1 }, findings: {} },
  });
  const claim = { lane: "SOCCERWAY_BACKFILL", run_id: "background", sync_type: "SOCCERWAY_BACKFILL", status: "RUNNING" };
  const queued = { ...run("queued", "SOCCERWAY_BACKFILL", "QUEUED", now), queue_position: 1, parameters: { soccerway_manual: true, from_date: "2022-07-01" }, requested_date: "2025-06-30" };
  await page.route("http://127.0.0.1:8080/v1/admin/sync-runs", (route) => route.fulfill({ json: {
    runs: requests.length ? [queued, background, completed] : [background, completed], coverage,
    provider_configuration: { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "1m0s" },
    eligibility: { claims: [claim], operations: { SOCCERWAY_BACKFILL: {
      lanes: [claim.lane], conflicts: [claim], eligible: true, queues: true,
      reason: "Request will wait for the current Soccerway run to reach a safe handoff.",
    } } },
  } }));
  await page.route("http://127.0.0.1:8080/v1/admin/sync/soccerway-backfill", (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, json: queued });
  });
  await page.goto("/admin/data-sync");
  await page.getByText("Advanced operations", { exact: true }).click();
  await expect(page.getByText("Match statistics published")).toBeVisible();
  const failure = page.getByText("Enrichment failures (1)", { exact: true });
  await failure.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("RICH_FEED:player_statistics: Source feed request failed (1)")).toBeVisible();
  const form = page.getByRole("form", { name: "Soccerway fixtures and historical backfill" });
  const submit = form.getByRole("button", { name: "Acquire Soccerway Fixtures and Backfill" });
  await expect(submit).toBeDisabled();
  await form.getByLabel("Soccerway from date (UTC)").fill("2022-07-01");
  await form.getByLabel("Soccerway through date (UTC)").fill("2025-06-30");
  await submit.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Queued · 2022-07-01 to 2025-06-30 \(UTC\) · Position 1/)).toBeVisible();
  expect(requests[0]).toEqual({ from_date: "2022-07-01", date: "2025-06-30" });
  await expect(page.getByRole("button", { name: "Refresh forecasts" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "Collect predictions" })).toBeEnabled();
  await form.getByRole("checkbox", { name: "Full History" }).check();
  await expect(form.getByLabel("Soccerway through date (UTC)")).toBeDisabled();
  await submit.click();
  await expect.poll(() => requests[1]).toEqual({ full_history: true });
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
