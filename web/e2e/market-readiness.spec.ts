import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import fixture from "../test-fixtures/market-capability-summary.json";
import { screenshots } from "./screenshots";

// The competition and season selectors come from the mock Admin API on the server;
// the readiness report itself is requested on demand by the browser.
async function chooseScope(page: import("@playwright/test").Page) {
  // A label that wraps a select also names it with the selected option.
  await page.getByRole("combobox", { name: /^Competition/ }).selectOption({ label: "England — Premier League" });
  await expect(page.getByRole("combobox", { name: /^Season/ })).toHaveValue(fixture.season_id);
  await page.getByText("Advanced", { exact: true }).click();
  const at = new Date(fixture.knowledge_cutoff);
  const local = new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  await page.getByLabel("Knowledge cutoff", { exact: true }).fill(local);
  await page.getByRole("button", { name: "Check readiness" }).click();
}

test("market readiness uses readable selectors, stays diagnostic and retries locally", async ({ page }, info) => {
  let failed = true;
  const writes: string[] = [];
  page.on("request", (request) => { if (request.method() === "POST") writes.push(request.url()); });
  await page.route("http://127.0.0.1:8080/v1/admin/market-capabilities?**", (route) => failed
    ? route.fulfill({ status: 503, json: { error: "Qualification temporarily unavailable" } }) : route.fulfill({ json: fixture }));
  await page.goto("/admin/market-readiness");
  await expect(page.getByRole("heading", { name: "Market Readiness", exact: true })).toBeVisible();
  await expect(page.getByText(/UUID/)).toHaveCount(0);
  await chooseScope(page);
  await expect(page.getByText("Qualification temporarily unavailable", { exact: true })).toBeVisible();
  failed = false;
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByText(/Data readiness only/)).toBeVisible();
  const goals = page.getByText(/^Match result and goals — \d+ markets$/);
  await goals.focus(); await page.keyboard.press("Enter");
  await expect(page.getByText("More data required", { exact: true }).first()).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await screenshots(page, info, "market-readiness");
  expect(writes).toEqual([]);
});

test("market readiness fits a 320px screen", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile-only assertion");
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/admin/market-readiness");
  await expect(page.getByRole("button", { name: "Check readiness" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
