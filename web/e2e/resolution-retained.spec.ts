import { backendRequired } from "./resolution-backend";
import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

test("retained backend resolves real read-only cases through Go and Python", async ({ page }) => {
  test.skip(backendRequired(), "started by the disposable database acceptance harness");
  test.setTimeout(120_000);
  const cases = page.getByRole("list", { name: "Resolution cases" });
  await page.goto("/admin/resolution?q=Brentford+FC&provider=football_data_org");
  await expect(page.getByText("Showing 1–1 of 1")).toBeVisible();
  await cases.getByRole("button").first().click();
  await expect(page.getByRole("article").getByRole("heading").first()).toBeVisible({ timeout: 30_000 });
  await page.getByRole("article").getByRole("button", { name: "Show history for this case" }).click();
  await expect(page).toHaveURL(/tab=history/);
  await expect(cases.getByRole("listitem").first()).toBeVisible();
  await page.goto("/admin/resolution?tab=missing&section=files");
  await expect(cases.getByText(/api_football/).first()).toBeVisible();
  await cases.getByRole("button", { name: "Review unavailable file" }).first().click();
  await expect(page.getByRole("article").getByText("Blocked", { exact: true }).first()).toBeVisible({ timeout: 30_000 });
  await page.goto("/admin/resolution?tab=parity");
  await expect(page.getByText("Showing 1–11 of 11")).toBeVisible();
  await page.goto("/admin/resolution?tab=cutover");
  await expect(page.getByText("Showing 1–13 of 13")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Apply/ })).toHaveCount(0);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
