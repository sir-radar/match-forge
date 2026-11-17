import { approveResolutionDecision, backendRequired } from "./resolution-backend";
import { expect, test } from "@playwright/test";

test("owner recovers original registered bytes through real Admin", async ({ page }) => {
  const key = process.env.MATCHFORGE_RESOLUTION_FILE_CASE;
  test.skip(backendRequired() || !key, "disposable file recovery database required");
  test.setTimeout(120_000);
  await page.goto(`/admin/resolution?tab=missing&section=files&open=${key}`);
  const review = page.getByRole("article");
  await expect(review.getByRole("combobox", { name: "Action" })).toHaveValue("RECOVER");
  const target = review.locator(`input[type=radio][value*=${JSON.stringify(process.env.MATCHFORGE_RESOLUTION_FILE_TARGET!)}]`);
  if (await target.count()) await target.check();
  await review.getByRole("textbox", { name: /Where the retained copy is/ }).fill("recovery/original.json");
  await approveResolutionDecision(page, review, "resolution-disposable-owner", "Owner verified original retained bytes and checksum");
  const control = `case-${key!.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
  const queuedCase = page.locator(`[aria-controls="${control}"]`);
  await expect(async () => {
    if (await queuedCase.count()) await review.getByRole("button", { name: "Recheck evidence" }).click({ timeout: 2000 });
    await expect(queuedCase).toHaveCount(0, { timeout: 2000 });
  }).toPass({ timeout: 45_000 });
  await expect(page.getByRole("region", { name: "Linked case" }).getByRole("status")).toContainText("Decision recorded");
});
