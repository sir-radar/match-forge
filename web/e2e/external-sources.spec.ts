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
  await expect(source.getByRole("cell", { name: "75% (3/4)" })).toBeVisible();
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
  // A client-side navigation streams the title back in; audit the settled document.
  await expect(page).toHaveTitle(/\S/);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("shows collection failures and excludes skipped records from success rate", async ({ page }) => {
  await page.goto("/admin/external-sources?view=activity");
  await expect(page.getByText("50% (2/4)", { exact: true })).toBeVisible();
  await page.getByText("Daily collection reliability (UTC)").click();
  await expect(page.getByText("2/4 successful · 1 partial · 1 failed · 3 skipped")).toBeVisible();
  const issue = page.getByText("The prediction table disappeared.");
  await expect(issue).toBeHidden();
  await page.locator("summary").filter({ hasText: "View issue" }).click();
  await expect(issue).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("adds a source, streams inspection and retains the tested preview after retirement", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "shared deterministic mock state uses one project");
  await page.goto("/admin/external-sources?date=2026-11-14");
  await page.getByText("Add Source", { exact: true }).click();
  await page.getByLabel("Prediction page URL").fill("https://fixture-source.example.com/");
  await page.getByLabel("Source name (optional)").fill("Fixture Source");
  await page.getByRole("button", { name: "Create source draft" }).click();

  const manager = page.getByRole("region", { name: "Fixture Source" });
  await expect(manager).toBeVisible();
  await expect(manager.getByText("Source job · succeeded")).toBeVisible();
  await manager.getByText("test · passed 2026-11-14").click();
  await expect(manager.getByRole("cell", { name: "Sample Home" })).toBeVisible();

  await manager.getByText("Access review and approval").click();
  const activate = manager.getByRole("button", { name: "Approve and activate" });
  await expect(activate).toBeDisabled();
  await manager.getByLabel("Owner credential").fill("mock-owner");
  await manager.getByLabel("Reason", { exact: true }).fill("Reviewed access and test evidence");
  await manager.getByLabel("Confirm this action").check();
  await activate.click();
  await expect(manager.getByText("active · declarative", { exact: true })).toBeVisible();

  await manager.getByLabel("Owner credential").fill("mock-owner");
  await manager.getByLabel("Confirm this action").check();
  await manager.getByRole("button", { name: "Retire source" }).click();
  await expect(manager.getByText("retired · declarative", { exact: true })).toBeVisible();
  await expect(manager.getByRole("cell", { name: "Sample Home" })).toBeVisible();
  await expect(manager.getByRole("button", { name: "Run collection" })).toHaveCount(0);
});
