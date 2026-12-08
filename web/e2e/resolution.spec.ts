import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

// Synthetic journeys against the deterministic mock Admin API (e2e/mock-admin-api.mjs).
// Real-backend journeys live in the resolution-*.spec.ts files.
test.skip(Boolean(process.env.MATCHFORGE_REMEDIATION_BACKEND), "synthetic fixture journeys");
test.describe.configure({ mode: "serial" });

const mock = `http://127.0.0.1:${process.env.MOCK_ADMIN_PORT ?? 58097}`;
const cases = (page: Page) => page.getByRole("list", { name: "Resolution cases" });
const row = (page: Page, text: string) => cases(page).getByRole("listitem").filter({ has: page.getByText(text, { exact: true }) });
async function mockLog(reset = false) { return (await (await fetch(`${mock}/__log${reset ? "?reset" : ""}`)).json()) as string[]; }
async function axe(page: Page) {
  // Client navigation can render the case before the streamed title arrives.
  await expect(page).toHaveTitle("Resolution Center | MatchForge");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
}

test("renders the overview and cases in the server response", async ({ request }, info) => {
  // The mock ignores kind, so it marks this project's requests in the shared log.
  const marker = `${info.project.name}-${Date.now()}`;
  const response = await request.get(`/admin/resolution?provider=api_football&kind=${marker}`);
  expect(response.headers()["cache-control"]).toContain("no-store");
  const html = await response.text();
  for (const text of ["What needs attention", "Needs your decision", "Proposed matches", "Resolving automatically", "Verify fixture integrity", "Waiting for owner approval", "Quarantined fixtures", "Inspect history qualification", "Club 1", "Club 25", "Review proposed match"]) expect(html).toContain(text);
  expect(html).not.toContain("Club 2<");
  expect(html).not.toContain("mock-owner");
  expect(html).not.toContain("58097");
  const reads = (await mockLog()).filter((entry) => entry.includes(marker));
  expect(reads).toEqual([`GET /v1/admin/resolution/identity?page=1&page_size=20&provider=api_football&kind=${marker}`]);
});

test("hydration makes no further Admin data requests and the page is accessible", async ({ page }) => {
  const after: string[] = [];
  await page.goto("/admin/resolution");
  await expect(row(page, "Club 2")).toBeVisible();
  // Automatic prefetch may request route shells. Hydration does not call the
  // Admin bridge to refill server-rendered sections.
  page.on("request", (request) => {
    const headers = request.headers();
    if (new URL(request.url()).pathname.startsWith("/admin") &&
        !headers["next-router-prefetch"] && !headers["next-router-segment-prefetch"]) after.push(request.url());
  });
  await page.waitForLoadState("networkidle");
  expect(after).toEqual([]);
  await axe(page);
});

test("hands off outstanding Release operations to their owner by keyboard", async ({ page }) => {
  await page.route(/\/v1\/admin\/releases\/events\?/, (route) => route.abort());
  await page.goto("/admin/resolution");
  const coordination = page.getByRole("region", { name: "Release operations", exact: true });
  await expect(coordination.getByRole("listitem")).toContainText("8 processed · 12 remaining (40%)");
  await expect(coordination.getByText("Waiting for confirmation of the reviewed scope.")).toBeVisible();
  await expect(coordination.getByRole("button")).toHaveCount(0);
  const releases = coordination.getByRole("link", { name: "Open Releases" });
  await releases.focus();
  await releases.press("Enter");
  await expect(page).toHaveURL(/\/admin\/releases#active-release-operations$/);
  await expect(page.getByRole("region", { name: "Outstanding post-deployment operations" })).toContainText("Verify fixture integrity");
});

test("filters, pagination and the open case live in the URL with back and forward", async ({ page }) => {
  await page.goto("/admin/resolution");
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page).toHaveURL(/page=2/);
  await expect(page.getByText("Showing 21–25 of 25")).toBeVisible();
  await page.goBack();
  await expect(page.getByText("Showing 1–20 of 25")).toBeVisible();
  await page.getByRole("link", { name: "Fixture Review" }).click();
  await expect(page).toHaveURL(/tab=fixtures/);
  await expect(row(page, "Northside vs Southside")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("link", { name: "Fixture Review" })).toHaveAttribute("aria-current", "page");
});

test("search is debounced and an empty match explains itself with Clear filters", async ({ page }, info) => {
  // The mock ignores kind, so it marks this project's requests in the shared log.
  const marker = `${info.project.name}-${Date.now()}`;
  await page.goto(`/admin/resolution?kind=${marker}`);
  await expect(row(page, "Club 2")).toBeVisible();
  const search = page.getByRole("searchbox", { name: "Search", exact: true });
  // Key presses do not wait for the server-rendered input to become interactive.
  await expect(search).toBeEnabled();
  await search.pressSequentially("Club 25", { delay: 20 });
  await expect(page).toHaveURL(/q=Club\+25/);
  await expect(row(page, "Club 25")).toBeVisible();
  const searches = (await mockLog()).filter((entry) => entry.includes(marker) && entry.includes("q="));
  expect(searches.length).toBeLessThanOrEqual(2);
  await search.fill("no such club");
  await expect(page.getByText("No results match the selected filters.")).toBeVisible();
  await page.getByRole("button", { name: "Clear filters" }).first().click();
  await expect(page.getByText("Showing 1–20 of 25")).toBeVisible();
});

for (const [term, title, detail] of [
  ["__busy", "The service is busy", "Another operation is using this data"],
  ["__timeout", "The request took too long", "Narrow the filters"],
  ["__crash", "Something went wrong", "Reference abc123def456"],
  ["__shape", "The API and web releases do not match", "Restart the API and web app"],
] as const) {
  test(`classifies a ${term.slice(2)} failure without hiding it as empty`, async ({ page }) => {
    await page.goto(`/admin/resolution?q=${term}`);
    // The deletions panel raises its own alert for the same failure; check the cases one.
    const alert = page.getByRole("main").getByRole("alert").filter({ hasText: title });
    await expect(alert).toHaveCount(1);
    await expect(alert).toContainText(detail);
    await expect(page.getByText("There are currently no issues requiring attention.")).toHaveCount(0);
  });
}

test("keeps the last good results visible when a refresh fails", async ({ page }) => {
  const clientScripts = Promise.withResolvers<void>();
  await page.route("**/_next/static/**/*.js", async (route) => {
    await clientScripts.promise;
    await route.continue();
  });
  const search = page.getByRole("searchbox", { name: "Search", exact: true });
  try {
    await page.goto("/admin/resolution", { waitUntil: "commit" });
    await expect(row(page, "Club 2")).toBeVisible();
    await expect(search).toBeDisabled();
  } finally {
    clientScripts.resolve();
  }
  await search.fill("__busy");
  await expect(page).toHaveURL(/q=__busy/);
  // The deletions panel raises its own alert for the same failure; check the cases one.
  const alert = page.getByRole("main").getByRole("alert").filter({ hasText: "Showing the last loaded results" });
  await expect(alert).toHaveCount(1);
  await expect(row(page, "Club 2")).toBeVisible();
  await expect(page.getByText("These results may be out of date.")).toBeVisible();
});

test("journey: verify a proposed team mapping with owner approval", async ({ page }) => {
  await page.goto("/admin/resolution");
  await row(page, "Club 1").getByRole("button", { name: "Review proposed match" }).click();
  const review = page.getByRole("article");
  await expect(review.getByRole("heading", { name: "Existing explicit crosswalk." })).toBeFocused();
  await expect(review.getByRole("combobox", { name: "Action" })).toHaveValue("APPROVE");
  await expect(review.getByText("Quarantine mapping: Only a verified mapping can be quarantined", { exact: false })).toBeAttached();
  await review.getByRole("textbox", { name: "Why" }).fill("Explicit crosswalk matches the retained provider source");
  await review.getByRole("button", { name: "Preview the change" }).click();
  await expect(review.getByRole("heading", { name: /^Ready to apply/ })).toBeVisible();
  const apply = review.getByRole("button", { name: "Apply: Verify mapping" });
  await expect(apply).toBeDisabled();
  await axe(page);
  await review.getByLabel("Owner credential").fill("wrong-credential");
  await review.getByRole("checkbox", { name: "I approve this exact change." }).check();
  await apply.click();
  await expect(review.getByRole("alert")).toContainText("Admin access was denied");
  await review.getByLabel("Owner credential").fill("mock-owner");
  await review.getByRole("checkbox", { name: "I approve this exact change." }).check();
  await apply.click();
  await expect(review.getByRole("status").filter({ hasText: "Decision recorded" })).toContainText("Queued");
});

test("journey: a production cutover is explained as prohibited and an isolated rehearsal is offered", async ({ page }) => {
  await page.goto("/admin/resolution?tab=cutover");
  await row(page, "Read models").getByRole("button", { name: "Inspect migration blocker" }).click();
  const review = page.getByRole("article");
  await expect(review.getByRole("combobox", { name: "Action" })).toHaveValue("REHEARSE_STAGE");
  await expect(review.getByRole("option", { name: /Switch production stage/ })).toHaveCount(0);
  await review.getByText(/Actions not available/).click();
  await expect(review.getByRole("listitem").filter({ hasText: "Switch production stage" })).toContainText("Production switching is prohibited");
  await expect(review.getByText("Legacy", { exact: true })).toBeVisible();
});

test("journey: recover a missing result and report a genuinely unavailable outcome without a false failure", async ({ page }) => {
  await page.goto("/admin/resolution?tab=missing");
  await row(page, "Bath vs Bristol").getByRole("button", { name: "Verify fixture identity first" }).click();
  await expect(page.getByText("Verify the fixture identity first")).toBeVisible();
  await expect(page.getByRole("button", { name: "Recover this result" })).toHaveCount(0);
  await row(page, "Leeds vs Hull").getByRole("button", { name: "Recover missing result" }).click();
  await page.getByRole("button", { name: "Recover this result" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Recovery run" })).toContainText("Queued");
  await page.getByRole("button", { name: "Check progress" }).click();
  const outcome = page.getByRole("status").filter({ hasText: "Recovery run" });
  await expect(outcome).toContainText("Succeeded");
  await expect(outcome).toContainText("No records returned");
  await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0);
});

test("journey: a compatible batch reports per-case success and exclusion", async ({ page }) => {
  await page.goto("/admin/resolution");
  await page.getByRole("checkbox", { name: "Select Club 2", exact: true }).check();
  await page.getByRole("checkbox", { name: "Select Club 3", exact: true }).check();
  const batch = page.getByRole("region", { name: "Batch review" });
  await batch.getByRole("textbox", { name: "Why" }).fill("Each case still needs provider proof");
  await batch.getByRole("button", { name: "Preview each case" }).click();
  await expect(batch.getByText(/1 ready/)).toBeVisible();
  await expect(batch.getByText(/overlapping identity or fixture effects/)).toBeVisible();
  await batch.getByLabel("Owner credential").fill("mock-owner");
  await batch.getByRole("checkbox", { name: /I approve these 1 changes/ }).check();
  await batch.getByRole("button", { name: "Apply to 1 cases" }).click();
  await expect(batch.getByRole("status")).toContainText("1 applied, 0 not applied");
});

test("journey: open a case's full history from its review", async ({ page }) => {
  await page.goto("/admin/resolution?q=Club+2&open=team:00000000-0000-4000-8000-000000000002");
  await page.getByRole("article").getByRole("button", { name: "Show history for this case" }).click();
  await expect(page).toHaveURL(/tab=history/);
  await expect(page).toHaveURL(/key=team/);
  await expect(page.getByRole("button", { name: "Clear filters" })).toBeVisible();
});

test("reflows at 320px without horizontal scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/admin/resolution?tab=missing");
  await expect(row(page, "Leeds vs Hull")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await axe(page);
});
