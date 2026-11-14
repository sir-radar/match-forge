import { approveResolutionDecision, backendRequired } from "./resolution-backend";
import { expect, test } from "@playwright/test";

test("owner corrects a contradicted team mapping through real Go and Python", async ({ page }) => {
  test.skip(backendRequired() || !process.env.MATCHFORGE_RESOLUTION_TARGET, "disposable decision database required");
  test.setTimeout(120_000);
  await page.goto(`/admin/resolution?open=team:${process.env.MATCHFORGE_RESOLUTION_SOURCE}`);
  const review = page.getByRole("article");
  await review.getByRole("combobox", { name: "Action" }).selectOption("CORRECT");
  await review.locator(`input[type=radio][value*="${process.env.MATCHFORGE_RESOLUTION_TARGET}"]`).first().check();
  await approveResolutionDecision(page, review, "resolution-disposable-owner", "Owner reviewed exact retained identifiers and prospective impact");
  await review.getByRole("button", { name: "Show history for this case" }).click();
  await expect(page.getByRole("list", { name: "Resolution cases" }).getByText("Correct", { exact: true }).first()).toBeVisible();
});
