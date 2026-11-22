import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

// Synthetic bulk approval of external associations against the mock Admin API. Each
// run uses its own provider namespace, so approvals never leak between projects.
test.skip(Boolean(process.env.MATCHFORGE_REMEDIATION_BACKEND), "synthetic fixture journeys");

const bar = (page: Page) => page.getByRole("region", { name: "Bulk approval" });
const cases = (page: Page) => page.getByRole("list", { name: "Resolution cases" });

async function approve(page: Page, count: number) {
  await bar(page).getByRole("button", { name: `Approve selected (${count})` }).click();
  const dialog = page.getByRole("dialog", { name: `Approve ${count} fixture associations` });
  await expect(dialog.getByRole("listitem")).toHaveCount(count);
  await dialog.getByRole("button", { name: "Check selected records" }).click();
  await expect(dialog.getByText(`${count} ready`)).toBeVisible();
  expect((await new AxeBuilder({ page }).include("[role=dialog]").analyze()).violations).toEqual([]);
  await dialog.getByLabel("Owner credential").fill("mock-owner");
  await dialog.getByLabel(/I confirm each listed association/).check();
  await dialog.getByRole("button", { name: `Approve ${count} associations` }).click();
  const results = dialog.getByRole("region", { name: "Bulk approval results" });
  await expect(results.getByRole("status")).toHaveText(`${count} approved, 0 already resolved, 0 skipped, 0 failed.`);
  await dialog.getByRole("button", { name: "Close" }).click();
}

test("approves 40 Contextual Matches and 25 Needs Review records with one confirmation each", async ({ page }, info) => {
  test.setTimeout(120_000);
  const provider = `bulk-${info.project.name}-${Date.now()}`;
  await page.goto(`/admin/resolution?tab=external&provider=${provider}&status=CONTEXTUAL_MATCH`);
  await expect(cases(page).getByRole("listitem")).toHaveCount(20);
  await expect(cases(page).getByText("Proposed: Home 1 vs Away 1 · Test League")).toBeVisible();

  // Selections persist across pages; the bar says how many the current page hides.
  await bar(page).getByRole("button", { name: "Select all displayed" }).click();
  await expect(bar(page).getByRole("status")).toHaveText(/^20 selected$/);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(bar(page).getByRole("status")).toHaveText("20 selected · 20 not shown by the current filters or page");
  await bar(page).getByRole("button", { name: "Select all displayed" }).click();
  await expect(bar(page).getByRole("status")).toHaveText("40 selected · 20 not shown by the current filters or page");
  await approve(page, 40);
  // Approved records leave the pending category without a full page reload.
  await expect(page.getByRole("button", { name: /Contextual match 5$/ })).toBeVisible();
  await expect(bar(page).getByRole("status")).toHaveText(/^0 selected$/);

  await page.goto(`/admin/resolution?tab=external&provider=${provider}&status=NEEDS_REVIEW`);
  const held = cases(page).getByRole("listitem").filter({ hasText: "Pick NR 1 ·" });
  await expect(held.getByText(/Needs individual review/)).toBeVisible();
  await expect(held.getByRole("checkbox")).toBeDisabled();
  await bar(page).getByRole("button", { name: "Select all displayed" }).click();
  await expect(bar(page).getByRole("status")).toHaveText(/^18 selected$/);
  await page.getByRole("button", { name: "Next" }).click();
  await bar(page).getByRole("button", { name: "Select all displayed" }).click();
  await approve(page, 25);
  await expect(page.getByRole("button", { name: /Needs review 2$/ })).toBeVisible();
  await expect(cases(page).getByRole("listitem")).toHaveCount(2);
});

test("keeps individual approval and clears a selection on request", async ({ page }, info) => {
  const provider = `bulk-${info.project.name}-clear-${Date.now()}`;
  await page.goto(`/admin/resolution?tab=external&provider=${provider}&status=CONTEXTUAL_MATCH`);
  const first = cases(page).getByRole("listitem").first();
  await first.getByRole("checkbox").check();
  await expect(bar(page).getByRole("button", { name: "Approve selected (1)" })).toBeEnabled();
  await expect(first.getByRole("button", { name: "Review prediction fixture" })).toBeVisible();
  await bar(page).getByRole("button", { name: "Clear selection" }).click();
  await expect(bar(page).getByRole("button", { name: "Approve selected (0)" })).toBeDisabled();
});
