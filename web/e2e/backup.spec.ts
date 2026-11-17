import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import fixture from "../test-fixtures/backup-status.json";

test("manual backup confirmation, progress, cancellation and accessible reflow", async ({ page }, testInfo) => {
  let status = "";
  let submissions = 0;
  let requestId = "10000000-0000-4000-8000-000000000001";
  const run = () => ({ run_id: requestId, sync_type: "MANUAL_BACKUP", status, requested_at: "2026-11-10T11:00:00Z", started_at: null, finished_at: null, requested_date: null, parameters: { scope: fixture.availability.scope, unavailable_sha256: fixture.availability.unavailable_sha256 }, summary: { current_phase: "Verifying snapshot files" }, error_message: null, log_path: null });
  await page.route("http://127.0.0.1:8080/v1/admin/**", async (route) => {
    const url = route.request().url();
    if (url.endsWith("/stop")) { status = "CANCELLED"; await route.fulfill({ json: run() }); return; }
    if (route.request().method() === "POST" && url.endsWith("/backup")) {
      expect(route.request().postDataJSON()).toMatchObject({
        confirmed: true, scope: "RECOVERABLE_ONLY", unavailable_sha256: fixture.availability.unavailable_sha256,
      });
      requestId = route.request().postDataJSON().request_id;
      status = "QUEUED"; submissions++; await route.fulfill({ status: 202, json: run() }); return;
    }
    await route.fulfill({ json: { ...fixture, runs: status ? [run()] : [], safe_to_eject: !status, release_readiness: { decision: "BLOCKED", risk: "HIGH", observed_at: "2026-11-17T01:00:00Z", reason: "Active storage work.", pitr: "DISABLED" } } });
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/admin/backup");
  await page.getByRole("button", { name: /^(Refresh drive status|Retry status)$/ }).click();
  const backup = page.getByRole("button", { name: "Back Up Now" });
  await expect(backup).toBeEnabled();
  expect(submissions).toBe(0);
  const readiness = page.getByRole("region", { name: "Release Readiness" });
  await expect(readiness).toContainText("Blocked");
  await expect(readiness).toContainText("Active storage work.");
  await expect(readiness).toContainText("Disabled at last WAL check");
  await expect(readiness).toContainText("soft target");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await page.screenshot({ path: testInfo.outputPath("backup-admin.png"), fullPage: true });
  await backup.focus(); await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Confirm manual backup" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Confirm recoverable-only backup" })).toBeFocused();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Backup in progress" })).toBeVisible();
  expect(submissions).toBe(1);
  await expect(backup).toBeDisabled();
  await page.getByRole("button", { name: "Cancel backup" }).click();
  await expect(page.getByRole("cell", { name: "CANCELLED", exact: true })).toBeVisible();
  await page.setViewportSize({ width: 320, height: 850 });
  await expect(backup).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.addStyleTag({ content: "p {line-height:1.5!important;margin-bottom:2em!important} * {letter-spacing:.12em!important;word-spacing:.16em!important}" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.emulateMedia({ forcedColors: "active" });
  await expect(backup).toBeVisible();
});

test("backup status distinguishes a browser network failure and recovers on retry", async ({ page }) => {
  const endpoint = "http://127.0.0.1:8080/v1/admin/backup";
  const alert = page.getByRole("main").getByRole("alert");
  await page.route(endpoint, (route) => route.abort("failed"), { times: 1 });
  await page.goto("/admin/backup");
  await page.getByRole("button", { name: /^(Refresh drive status|Retry status)$/ }).click();
  await expect(alert).toContainText("The browser could not reach the backup API");
  await expect(page.getByRole("button", { name: "Back Up Now" })).toBeDisabled();
  await expect(page.getByText(/awaiting setup/)).toHaveCount(0);

  await page.route(endpoint, (route) => route.fulfill({ json: fixture }));
  await page.getByRole("button", { name: "Retry status" }).press("Enter");
  await expect(page.getByText("Authenticated encrypted repository")).toBeVisible();
  await expect(alert).toHaveCount(0);
});
