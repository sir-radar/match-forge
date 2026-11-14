import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test.skip(Boolean(process.env.MATCHFORGE_REMEDIATION_BACKEND), "synthetic fixture journey");

test("renders the private source audit on the server", async ({ request, page }) => {
  const path = "/admin/external-sources?view=audit&date=2026-11-14";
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

test("searches the registry and opens source details without leaving the table", async ({ page }) => {
  await page.goto("/admin/external-sources?date=2026-11-14");
  const source = page.getByRole("row").filter({ hasText: "Example Predictions" });
  await expect(source).toBeVisible();
  const details = source.locator("summary");
  await details.focus();
  await page.keyboard.press("Enter");
  await expect(source.getByRole("link", { name: "example.com" })).toBeVisible();
  await expect(source.getByRole("link", { name: "View audit for Example Predictions" })).toHaveAttribute("href", /source=example/);
  const documentNavigations: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "document") documentNavigations.push(request.url());
  });
  await page.getByRole("searchbox", { name: "Search sources" }).fill("missing");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page).toHaveURL(/q=missing/);
  await expect(page.getByRole("status")).toContainText("No sources match the search");
  await page.getByRole("link", { name: "Clear search" }).click();
  await expect(source).toBeVisible();
  expect(documentNavigations).toEqual([]);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("shows collection failures and excludes skipped records from success rate", async ({ page }) => {
  await page.goto("/admin/external-sources?view=activity");
  await expect(page.getByText("50% (2/4)", { exact: true })).toBeVisible();
  const issue = page.getByText("The prediction table disappeared.");
  await expect(issue).toBeHidden();
  await page.locator("summary").filter({ hasText: "View issue" }).click();
  await expect(issue).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
