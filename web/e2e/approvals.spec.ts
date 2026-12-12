import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const path = "/admin/approvals";

// Issue #463: the PR approval queue is retired. The old URL explains the
// GitHub merge policy and never asks for an approval, passkey or review refresh.
test("the retired Approvals page points to GitHub merge and never requests approval", async ({ request, page }) => {
  const response = await request.get(path);
  expect(response.ok()).toBe(true);
  const html = await response.text();
  expect(html).toContain("<h1>Approvals retired</h1>");
  expect(html).toContain("Merge pull request");
  for (const retired of ["owner-approve", "pr-review-refresh", "Manage owner passkeys", "Load approvals"]) {
    expect(html).not.toContain(retired);
  }
  await page.goto("/admin/releases");
  await expect(page.getByRole("navigation", { name: "Admin navigation" }).getByRole("link", { name: "Approvals" }))
    .toHaveCount(0);
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Approvals retired", exact: true })).toBeVisible();
  if (test.info().project.name === "mobile") {
    await page.setViewportSize({ width: 320, height: 800 });
    const navigation = page.getByRole("navigation", { name: "Admin navigation" });
    await expect(navigation.getByRole("link")).toHaveCount(10);
    const heading = await page.getByRole("heading", { name: "Approvals retired", exact: true }).boundingBox();
    // Ten links take four rows here; the heading still starts in the top half.
    expect(heading?.y).toBeLessThan(400);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  }
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
