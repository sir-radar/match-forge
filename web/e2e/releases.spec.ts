import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test.skip(Boolean(process.env.MATCHFORGE_REMEDIATION_BACKEND), "synthetic paginated release fixture");

test("release rehearsal comparison stays visible across history pages", async ({ page }) => {
  await page.route(/\/v1\/admin\/releases\/events\?/, (route) => route.abort());
  await page.goto("/admin/releases");
  const detail = page.getByRole("region", { name: /Latest release/ });
  const history = page.getByRole("region", { name: "Release history", exact: true });
  await expect(detail.getByText(/50% faster/)).toBeVisible();
  await expect(history.getByRole("row")).toHaveCount(21);
  const next = history.getByRole("link", { name: "Next" });
  await next.focus();
  await next.press("Enter");
  await expect(page).toHaveURL(/page=2#release-history$/);
  await expect(history.getByRole("row")).toHaveCount(2);
  await expect(detail.getByText(/20 min 0 s previously/)).toContainText("10 min 0 s now");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
