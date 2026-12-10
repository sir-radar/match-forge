import { expect, test, type Page } from "@playwright/test";
import { existsSync } from "node:fs";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";

// Full path PostgreSQL commit -> Go SSE -> Next bridge -> React, against the
// disposable real API started by tests/integration/test_live_events_browser.py.
// The harness commits each change only after this page says it is ready, so a
// visible change proves delivery to an already-open page without a reload.
const backend = process.env.MATCHFORGE_LIVE_EVENTS_BACKEND;
const signals = process.env.MATCHFORGE_LIVE_EVENTS_SIGNALS ?? "";
const rounds = Number(process.env.MATCHFORGE_LIVE_EVENTS_ROUNDS ?? 5);

async function handoff(name: string) {
  await writeFile(join(signals, `${name}.ready`), "");
  await expect.poll(() => existsSync(join(signals, `${name}.done`)), { timeout: 20_000, intervals: [50] }).toBe(true);
}

async function seen(name: string) {
  await writeFile(join(signals, `${name}.seen`), String(Date.now()));
}

async function openDay(page: Page) {
  await page.goto("/");
  await page.getByLabel("Selected date").fill("2030-01-01");
  await expect(page.getByRole("button", { name: /Home.*Away/ })).toBeVisible();
  await expect(page.getByText("Live updates connected")).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  test.skip(!backend, "started by the disposable database integration harness");
  await page.route("http://127.0.0.1:8080/**", async (route) => {
    const response = await route.fetch({ url: route.request().url().replace("http://127.0.0.1:8080", backend!) });
    await route.fulfill({ response });
  });
});

test("committed results reach an open fixture page without reload or polling", async ({ page }) => {
  test.setTimeout(120_000);
  let dayLoads = 0, targeted = 0, documents = 0;
  page.on("request", (request) => {
    const url = request.url();
    if (request.resourceType() === "document") documents++;
    if (url.includes("/v1/fixtures?")) {
      if (new URL(url).searchParams.has("fixtures")) targeted++;
      else dayLoads++;
    }
  });
  await openDay(page);
  const initialDocuments = documents, initialDayLoads = dayLoads;
  for (let round = 1; round <= rounds; round++) {
    await handoff(`result-${round}`);
    await expect(page.getByText(`${round + 1}–1`, { exact: true })).toBeVisible({ timeout: 10_000 });
    await seen(`result-${round}`);
  }
  expect(documents).toBe(initialDocuments);
  expect(dayLoads).toBe(initialDayLoads);
  expect(targeted).toBeGreaterThanOrEqual(1);
  expect(targeted).toBeLessThanOrEqual(rounds);
  // A reconnect after an API-side disconnect resumes without losing a change.
  await handoff("restart");
  await expect(page.getByText("Live updates connected")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("9–9", { exact: true })).toBeVisible({ timeout: 20_000 });
});

test("Data Sync shows committed progress and completion while open", async ({ page }) => {
  await page.goto("/admin/data-sync");
  await expect(page.getByText("Live updates connected")).toBeVisible({ timeout: 20_000 });
  await handoff("sync-start");
  await expect(page.getByText("Checking first fixture").first()).toBeVisible({ timeout: 10_000 });
  await handoff("sync-progress");
  await expect(page.getByText("Checking second fixture").first()).toBeVisible({ timeout: 10_000 });
  await handoff("sync-finish");
  // A finished run leaves the running strip; its outcome is in the audit log.
  await expect(page.getByRole("status").filter({ hasText: "Checking second fixture" })).toHaveCount(0, { timeout: 10_000 });
});
