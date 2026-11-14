import { approveResolutionDecision, backendRequired, untilCase } from "./resolution-backend";
import { expect, test } from "@playwright/test";

test("owner rehearses the isolated projection and production stays on the legacy route", async ({ page }) => {
  test.skip(backendRequired() || !process.env.MATCHFORGE_RESOLUTION_STAGES, "disposable stage database required");
  test.setTimeout(120_000);
  await page.goto("/admin/resolution?tab=cutover&open=stage:8");
  const review = page.getByRole("article");
  await expect(review.getByRole("combobox", { name: "Action" })).toHaveValue("REHEARSE_STAGE");
  await expect(review.getByRole("option", { name: /Switch production stage/ })).toHaveCount(0);
  await approveResolutionDecision(page, review, "resolution-disposable-owner", "Rehearse real fixture projection and restore prior route; production remains blocked");
  await untilCase(page, async (current) => {
    await expect(current.getByText("Rehearsal pass rolled back", { exact: true })).toBeVisible({ timeout: 2000 });
  });
  await expect(page.getByRole("article").getByText("Legacy", { exact: true })).toBeVisible();
  await expect(page.getByRole("article").getByText("Blocked", { exact: true }).first()).toBeVisible();
});
