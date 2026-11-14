import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test.skip(Boolean(process.env.MATCHFORGE_REMEDIATION_BACKEND), "synthetic fixture journey");

test("renders the private source audit on the server", async ({ request, page }) => {
  const path = "/admin/external-sources?date=2026-11-14";
  const response = await request.get(path);
  expect(response.ok()).toBeTruthy();
  expect(response.headers()["cache-control"]).toContain("no-store");
  const html = await response.text();
  expect(html).toContain("Example Predictions");
  expect(html).toContain("Source Access &amp; Adapter Performance Audit");

  await page.goto(path);
  await expect(page.getByRole("heading", { name: "External Prediction Sources" })).toBeVisible();
  await expect(page.getByRole("rowheader", { name: "Example Predictions" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "50%" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "No comparisons" })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
