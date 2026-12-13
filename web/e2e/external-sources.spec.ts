import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

test.skip(Boolean(process.env.MATCHFORGE_REMEDIATION_BACKEND), "synthetic fixture journey");

function trackDocumentNavigations(page: Page) {
  const documents: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "document") documents.push(request.url());
  });
  return documents;
}

async function unlockOwner(page: Page, baseURL: string | undefined) {
  const response = await page.request.post("/admin/api/owner-session", { headers: { Origin: baseURL ?? "" }, data: { credential: "mock-owner" } });
  expect(response.status()).toBe(201);
}

test("renders source health on the server with a direct repair action", async ({ request, page }) => {
  const path = "/admin/external-sources?view=audit&date=2026-11-14";
  const response = await request.get(path);
  expect(response.ok()).toBeTruthy();
  expect(response.headers()["cache-control"]).toContain("no-store");
  const html = await response.text();
  expect(html).toContain("Example Predictions");
  expect(html).toContain("Source Access &amp; Adapter Health");

  await page.goto(path);
  const row = page.getByRole("row").filter({ hasText: "Example Predictions" });
  await expect(row.getByText("Website layout changed.")).toBeVisible();
  await expect(row.getByRole("button", { name: "Fix Mapping" })).toBeVisible();
  await expect(row.getByText("50%")).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("shows one primary action per source and searches without reloading", async ({ page }) => {
  await page.goto("/admin/external-sources?date=2026-11-14");
  const source = page.getByRole("row").filter({ hasText: "Example Predictions" });
  await expect(source).toBeVisible();
  await expect(source.getByRole("cell", { name: "75% (3/4)" })).toBeVisible();
  await expect(source.getByRole("button", { name: "Fix Mapping" })).toBeVisible();
  await expect(source.getByRole("button", { name: "Pause" })).toBeVisible();
  await expect(source.getByRole("button", { name: /Resume|Remove Draft/ })).toHaveCount(0);
  if (test.info().project.name === "mobile") {
    await page.setViewportSize({ width: 320, height: 800 });
    const registry = page.getByRole("region", { name: "Source registry table" });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
    expect(await registry.evaluate((element) => element.scrollWidth)).toBeGreaterThan(await registry.evaluate((element) => element.clientWidth));
  }
  const details = source.locator("summary").filter({ hasText: "Details" });
  await details.focus();
  await page.keyboard.press("Enter");
  await expect(source.getByRole("link", { name: "example.com" })).toBeVisible();
  const documents = trackDocumentNavigations(page);
  await page.getByRole("searchbox", { name: "Search sources" }).fill("missing");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page).toHaveURL(/q=missing/);
  await expect(page.getByRole("status").filter({ hasText: "No sources match the search" })).toBeVisible();
  await page.getByRole("link", { name: "Clear search" }).click();
  await expect(source).toBeVisible();
  expect(documents).toEqual([]);
  // A client-side navigation streams the title back in; audit the settled document.
  await expect(page).toHaveTitle(/\S/);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("explains collection outcomes and keeps empty days distinct from failures", async ({ page }) => {
  await page.goto("/admin/external-sources?view=activity");
  await expect(page.getByText("50% (2/4)", { exact: true })).toBeVisible();
  const failed = page.getByRole("row").filter({ hasText: "2026-11-13" });
  await expect(failed.getByText("Collection failed. MatchForge couldn't retrieve predictions", { exact: false })).toBeVisible();
  await expect(failed.getByRole("button", { name: "Retry" })).toBeVisible();
  const empty = page.getByRole("row").filter({ hasText: "2026-11-12" });
  await expect(empty.getByText("The page had no predictions for this day.")).toBeVisible();
  await expect(empty.getByText("None needed")).toBeVisible();
  const issue = page.getByText("The prediction table disappeared.");
  await expect(issue).toBeHidden();
  await page.getByRole("row").filter({ hasText: "2026-11-14" }).locator("summary").filter({ hasText: "View details" }).click();
  await expect(issue).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("shows durable recovery and retries only the requested day", async ({ page, baseURL }) => {
  await unlockOwner(page, baseURL);
  await page.goto("/admin/external-sources?view=activity&date=2026-11-14");
  const recovery = page.getByRole("region", { name: "Dates to collect again" });
  await expect(recovery.getByText(/2 retries.*Ready to retry/)).toBeVisible();
  await expect(recovery.getByText(/Awaiting publication.*Retry available from/)).toBeVisible();
  const retry = recovery.getByRole("button", { name: "Retry failed sources" });
  await retry.focus();
  await page.keyboard.press("Enter");
  await expect(recovery.getByRole("status")).toHaveText("Started 1 source retry.");
});

test("applies performance presets in one click and explains small samples", async ({ page }) => {
  await page.goto("/admin/external-sources?view=performance&date=2026-11-14");
  await expect(page.getByText("Strong recent results, but only 8 eligible settled predictions; too few to judge.")).toBeVisible();
  await expect(page.getByLabel("From")).toHaveCount(0);
  const documents = trackDocumentNavigations(page);
  await page.getByRole("link", { name: "Last 7 days" }).click();
  await expect(page).toHaveURL(/period=7/);
  await expect(page.getByRole("link", { name: "Last 7 days" })).toHaveAttribute("aria-current", "page");
  await page.getByRole("link", { name: "Custom range" }).click();
  await expect(page.getByLabel("From")).toBeVisible();
  await page.getByLabel("Market").selectOption("BTTS");
  await expect(page).toHaveURL(/market=BTTS/);
  expect(documents).toEqual([]);
  await expect(page.getByRole("link", { name: "View source Example Predictions" })).toHaveAttribute("href", /manage=example/);
  // A client-side navigation streams the title back in; audit the settled document.
  await expect(page).toHaveTitle(/\S/);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test.describe("owner workflows", () => {
  test.describe.configure({ mode: "serial" });
  test.skip(({ browserName }) => browserName !== "chromium", "shared deterministic mock state uses the desktop project");

  test("adds and activates a source in two submissions", async ({ page }) => {
    await page.goto("/admin/external-sources?date=2026-11-14");
    await page.getByLabel("Website address").fill("https://fixture-source.example.com/");
    await page.getByRole("button", { name: "Add Source" }).click();

    const manager = page.getByRole("region", { name: "Fixture Source" });
    await expect(manager.getByText("Checking website · Completed")).toBeVisible();
    await expect(manager.getByRole("cell", { name: "Sample Home" })).toBeVisible();
    const approval = manager.getByRole("region", { name: "Review & activate" });
    await expect(approval.getByText("result 1x2")).toBeVisible();
    const activate = approval.getByRole("button", { name: "Approve & Activate" });
    await expect(activate).toBeDisabled();
    await approval.getByLabel(/I confirm this website publishes/).check();
    await activate.click();
    // The owner session is locked, so the same submission asks for the credential once.
    await approval.getByLabel("Owner credential").fill("mock-owner");
    await approval.getByRole("button", { name: "Unlock & Approve & Activate" }).click();
    await expect(manager.getByText("Active. Predictions are collected on schedule.")).toBeVisible();
    await expect(page.getByText(/Owner actions unlocked until/)).toBeVisible();

    page.once("dialog", (dialog) => void dialog.accept());
    await manager.getByRole("button", { name: "Retire source" }).click();
    await expect(manager.getByText(/^Retired\./)).toBeVisible();
    await expect(manager.getByLabel("Owner credential")).toHaveCount(0);
    await expect(manager.getByRole("cell", { name: "Sample Home" })).toBeVisible();
    await expect(manager.getByRole("button", { name: "Collect now" })).toHaveCount(0);
  });

  test("rejects a wrong credential without performing the action", async ({ page }) => {
    await page.context().clearCookies();
    await page.goto("/admin/external-sources?date=2026-11-14&q=pausable");
    const source = page.getByRole("row").filter({ hasText: "Pausable Source" });
    await source.getByRole("button", { name: "Pause" }).click();
    await source.getByLabel("Owner credential").fill("wrong");
    await source.getByRole("button", { name: "Unlock & Pause" }).click();
    await expect(source.getByRole("alert")).toHaveText("The owner credential was not accepted. Check it and try again.");
    await expect(source.getByRole("button", { name: "Unlock & Pause" })).toBeVisible();
  });

  test("pauses and resumes in one action each", async ({ page, baseURL }) => {
    await unlockOwner(page, baseURL);
    await page.goto("/admin/external-sources?date=2026-11-14&q=pausable");
    const source = page.getByRole("row").filter({ hasText: "Pausable Source" });
    await source.getByRole("button", { name: "Pause" }).click();
    await expect(source.getByText("Paused", { exact: true })).toBeVisible();
    await source.getByRole("button", { name: "Resume" }).click();
    await expect(source.getByRole("button", { name: "Pause" })).toBeVisible();
    await expect(source.getByText("Active", { exact: true })).toBeVisible();
  });

  test("retries a failed collection in one action and never starts it twice", async ({ page, baseURL }) => {
    await unlockOwner(page, baseURL);
    await page.goto("/admin/external-sources?view=activity");
    const failed = page.getByRole("row").filter({ hasText: "2026-11-13" });
    await failed.getByRole("button", { name: "Retry" }).click();
    await expect(failed.getByText("Retry · Completed")).toBeVisible();
    await failed.getByRole("button", { name: "Retry" }).click();
    await expect(failed.getByRole("alert")).toHaveText("A source job is already running");
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
});
