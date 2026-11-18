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
  await expect(page).toHaveTitle("Releases · MatchForge");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("an Admin retry submits the pinned commit and shows stream updates", async ({ page, request }) => {
  const api = `http://127.0.0.1:${process.env.MOCK_ADMIN_PORT ?? "58097"}`;
  const snapshot = await request.get(`${api}/v1/admin/releases?page=1`, {
    headers: { Origin: `http://127.0.0.1:${process.env.PLAYWRIGHT_WEB_PORT ?? "3009"}` },
  });
  expect(snapshot.ok()).toBeTruthy();
  const initial = await snapshot.json();
  const failed = initial.releases[1];
  let publish!: () => void;
  const submitted = new Promise<void>((resolve) => { publish = resolve; });
  await page.route(/\/v1\/admin\/releases\/events\?/, async (route) => {
    await submitted;
    const deployed = {
      ...failed, state: "SUCCEEDED", step: "VERIFY", outcome: "Health verified.",
      retry_action: { reason: "Only an unreleased merge can be retried." },
      retry: { trigger: "ADMIN", request_id: failed.retry_action.token, requested_at: initial.updated_at },
    };
    const data = { ...initial, latest_merged: deployed, releases: [deployed, initial.releases[0], ...initial.releases.slice(2)] };
    await route.fulfill({
      contentType: "text/event-stream",
      headers: { "Access-Control-Allow-Origin": "*" },
      body: `event: release\ndata: ${JSON.stringify(data)}\n\n`,
    });
  });
  await page.goto("/admin/releases");
  const retry = page.getByRole("button", { name: /Retry release/ });
  await retry.focus();
  const response = page.waitForResponse((result) => result.url().endsWith("/admin/api/releases/retry"));
  await retry.press("Enter");
  expect((await response).status()).toBe(202);
  await expect(page.getByText("Retry queued for the release agent.")).toBeVisible();
  publish();
  await expect(page.getByRole("heading", { name: new RegExp(`Latest release.*${failed.sha.slice(0, 12)}.*Deployed`) })).toBeVisible();
  await expect(page.getByText(/Retry requested by Admin/)).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
