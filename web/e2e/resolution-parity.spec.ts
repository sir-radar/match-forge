import { approveResolutionDecision, backendRequired, untilCase } from "./resolution-backend";
import { expect, test } from "@playwright/test";

test("owner rechecks parity evidence without it becoming full parity", async ({ page }) => {
  test.skip(backendRequired() || !process.env.MATCHFORGE_RESOLUTION_PARITY, "disposable parity database required");
  test.setTimeout(120_000);
  await page.goto("/admin/resolution?tab=parity&open=parity:identity_and_canonical_state");
  const review = page.getByRole("article");
  await expect(review.getByRole("combobox", { name: "Action" })).toHaveValue("RECHECK_PARITY");
  await expect(review.getByText(/never a full production-scope parity run/).first()).toBeVisible();
  await approveResolutionDecision(page, review, "resolution-disposable-owner", "Recheck retained evidence; preserve incomplete production scopes and known conflicts");
  await untilCase(page, async (current) => {
    await expect(current.getByText(/^Succeeded/).first()).toBeVisible({ timeout: 2000 });
  });
  await expect(page.getByRole("article").getByText("Pass", { exact: true })).toHaveCount(0);
});
