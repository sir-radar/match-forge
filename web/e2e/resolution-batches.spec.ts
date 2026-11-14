import { backendRequired } from "./resolution-backend";
import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

test("owner applies a bounded independent batch through the real backend", async ({ page }) => {
  const keys = process.env.MATCHFORGE_RESOLUTION_BATCH_KEYS?.split(",");
  test.skip(backendRequired() || !keys, "disposable batch database required");
  test.setTimeout(120_000);
  await page.goto("/admin/resolution");
  for (const key of keys!) await page.locator(`input[type=checkbox][value="${key}"]`).check();
  const batch = page.getByRole("region", { name: "Batch review" });
  await batch.getByRole("combobox", { name: "Action for every selected case" }).selectOption("BLOCK");
  await batch.getByRole("textbox", { name: "Why" }).fill("Owner records each unresolved proof blocker independently");
  await batch.getByRole("button", { name: "Preview each case" }).click();
  await expect(batch.getByText(`${keys!.length} ready`)).toBeVisible({ timeout: 30_000 });
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await batch.getByLabel("Owner credential").fill("resolution-disposable-owner");
  await batch.getByRole("checkbox", { name: /I approve these/ }).check();
  await batch.getByRole("button", { name: `Apply to ${keys!.length} cases` }).click();
  await expect(batch.getByRole("status")).toContainText(`${keys!.length} applied, 0 not applied`, { timeout: 30_000 });
});
