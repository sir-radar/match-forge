import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { screenshots } from "./screenshots";

// The page server-renders the provider summary from the mock Admin API; browser
// reads of history and status are routed here.
test.beforeEach(async ({ page }) => {
  await page.route("http://127.0.0.1:8080/v1/admin/**", async (route) => {
    const url = route.request().url();
    if (route.request().method() === "POST") {
      await route.fulfill({ status: 202, json: { run_id: "fetch", sync_type: "FOTMOB_SYNC", status: "QUEUED", requested_at: "2026-11-16T07:21:00Z", started_at: null, finished_at: null, requested_date: "2026-11-16", parameters: {}, summary: {}, error_message: null, log_path: null } });
      return;
    }
    if (url.includes("/sync-runs/history")) {
      await route.fulfill({ json: { items: [{ run_id: "f1", sync_type: "FOTMOB_SYNC", status: "FAILED", requested_at: "2026-11-16T06:37:00Z", started_at: "2026-11-16T06:37:00Z", finished_at: "2026-11-16T06:37:09Z", requested_date: null, parameters: {}, summary: {}, error_message: "worker lease expired; safe to retry", log_path: null, retryable: true }], page_size: 25, total: 1, next_cursor: null, observed_at: "2026-11-16T07:20:30Z" } });
      return;
    }
    if (url.includes("/live-sync/providers")) {
      const window = new URL(url).searchParams.get("window");
      await route.fulfill({ json: { window, observed_at: "2026-11-16T07:21:30Z", configuration: { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "1m0s" }, providers: [] } });
      return;
    }
    await route.fulfill({ json: { runs: [], coverage: { eligible_history: 1, excluded_history: 0, provisional_fixtures: 0, verified_provider_matches: 0, identity_conflicts: 0, historical_matches: 1, competitions_with_history: 1, teams_with_10_matches: 1, teams_below_10_matches: 0, scheduled_fixtures: 0, forecast_available: 0, not_enough_history: 0, mapping_failures: 0, source_conflicts: 0, missing_live_scores: 0, fotmob_mapped: 0, fotmob_unmapped: 0, pitchapi_mapped: 0, pitchapi_unmapped: 0, fotmob_history: 0, pitchapi_history: 0, api_football_requests_used: 0, api_football_remaining: -1, api_football_exhausted: false }, provider_configuration: { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "1m0s" } } });
  });
});

test("live sync renders provider diagnostics on the server and stays accessible", async ({ page }, info) => {
  await page.goto("/admin/live-sync");
  await expect(page.getByRole("heading", { name: "Live Sync", exact: true })).toBeVisible();
  const fotmob = page.getByRole("region", { name: "FotMob" });
  await expect(fotmob.getByText("1,656", { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "API-Football" }).getByText("Not recorded")).toBeVisible();
  await expect(page.getByRole("region", { name: "Provider operations" }).getByText("worker lease expired; safe to retry")).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await screenshots(page, info, "live-sync");
});

test("monitoring window and manual fetch go through the backend", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", (request) => requests.push(`${request.method()} ${request.url()}`));
  await page.goto("/admin/live-sync");
  await page.getByLabel("Monitoring window").selectOption("7d");
  await expect.poll(() => requests.some((entry) => entry.includes("/live-sync/providers?window=7d"))).toBe(true);
  await page.getByText("Advanced: fetch a provider now").click();
  await page.getByRole("button", { name: "Fetch FotMob" }).click();
  await expect.poll(() => requests.some((entry) => entry.startsWith("POST") && entry.endsWith("/v1/admin/sync/fotmob"))).toBe(true);
});

test("live sync fits a 320px screen", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile-only assertion");
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/admin/live-sync");
  await expect(page.getByRole("heading", { name: "Provider operations" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});

test("submits an optional UTC scope for Soccerway through the live manual form", async ({ page }) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const requests: Record<string, unknown>[] = [];
  await page.route("http://127.0.0.1:8080/v1/admin/sync/soccerway-live", (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, json: {
      run_id: "soccerway-live-manual", sync_type: "SOCCERWAY_LIVE", status: "QUEUED", queue_position: 1,
      requested_at: "2026-11-24T12:00:00Z", started_at: null, finished_at: null, requested_date: "2026-11-24",
      parameters: { soccerway_manual: true, from_date: "2026-11-24" }, summary: {}, error_message: null, log_path: null,
    } });
  });
  await page.goto("/admin/live-sync");
  await page.getByText("Advanced: fetch a provider now").click();
  const form = page.getByRole("form", { name: "Soccerway live scores" });
  await form.getByLabel("Soccerway from date (UTC)").fill("2026-11-24");
  await form.getByLabel("Soccerway through date (UTC)").fill("2026-11-24");
  await form.getByRole("button", { name: "Sync Soccerway Now" }).click();
  await expect.poll(() => requests).toEqual([{ from_date: "2026-11-24", date: "2026-11-24" }]);
  await expect(page.getByRole("button", { name: "Fetch FotMob" })).toBeEnabled();
  expect(pageErrors).toEqual([]);
});
