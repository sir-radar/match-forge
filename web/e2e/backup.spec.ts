import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import fixture from "../test-fixtures/backup-status.json";

// A stand-in for the API's job control: the page only ever shows what this state says.
// The worker and the database behind it are covered by tests/integration/test_backup_jobs.py
// and the Go database tests.
type Job = Omit<typeof fixture.active, "state" | "stage" | "paused_at"> & { state: string; stage: string; paused_at: string | null };

async function backupService(page: Page) {
  const state = { active: null as Job | null, finished: { ...fixture.latest }, starts: 0, settings: fixture.schedule.settings as object };
  const view = () => ({
    ...fixture, active: state.active, last_finished: state.finished, drive_in_use: state.active !== null,
    generated_at: new Date().toISOString(), schedule: { ...fixture.schedule, settings: state.settings },
    ...(state.finished.state === "FAILED" ? { health: "FAILED", reasons: ["The last backup failed."] } : {}),
  });
  const detail = (id: string) => ({
    ...(id === state.active?.id ? { ...fixture.latest, ...state.active } : state.finished), id, job: null, destination: fixture.destination.configured,
    attempts: [{ run_id: "run", attempt: 1, kind: "START", from_stage: "PREPARING", started_at: fixture.latest.started_at, finished_at: fixture.latest.finished_at, outcome: state.finished.state, error_code: null, error_stage: null, error_message: null }],
    events: [{ id: 1, recorded_at: fixture.latest.started_at, kind: "REQUESTED", stage: null, actor: "admin", detail: {} }],
    retention_reason: "LAST_VERIFIED",
    verification: state.finished.state === "COMPLETED" ? { globals_restored: true, postgres_version: "18", manifest_sha256: "e".repeat(64), database_dump_bytes: 1e9 } : null,
  });
  const patch = (fields: Partial<Job>) => { state.active = { ...state.active!, ...fields, sequence: state.active!.sequence + 1, heartbeat_at: new Date().toISOString() }; };
  const finish = (result: string, fields: object = {}) => {
    state.finished = { ...fixture.latest, id: state.active!.id, state: result, ...fields };
    state.active = null;
  };
  const start = (id: string) => {
    state.starts++;
    state.active = { ...fixture.active, id, state: "RUNNING", stage: "CAPTURING", overall_progress: 0.05, sequence: 1, started_at: new Date().toISOString(), heartbeat_at: new Date().toISOString() };
  };
  const actions: Record<string, () => void> = {
    pause: () => patch({ state: "PAUSED", paused_at: new Date().toISOString(), can_pause: false, can_resume: true }),
    resume: () => patch({ state: "RUNNING", paused_at: null, can_pause: true, can_resume: false, attempts: 2 }),
    cancel: () => finish("CANCELLED", { can_retry: true }),
    retry: () => start(state.finished.id),
  };
  const post = async (route: Route, path: string) => {
    const body = route.request().postDataJSON();
    if (path === "") { start(body.request_id); return route.fulfill({ status: 202, json: { id: body.request_id } }); }
    if (path === "/preview") return route.fulfill({ json: { state: "READY", message: "Ready to back up.", scope: "FULL_RECOVERY", referenced_files: 12, referenced_bytes: 1e9, capture_bytes: 2e9, working_bytes: 3e9 } });
    if (path === "/schedule") { state.settings = body; return route.fulfill({ json: view() }); }
    const [, , id, action] = path.split("/");
    actions[action!]!();
    return route.fulfill({ json: detail(id!) });
  };
  await page.route("**/admin/api/backup**", (route) => backup(route));
  await page.route("**/admin/api/backup/**", (route) => backup(route));
  const backup = async (route: Route) => {
    const path = new URL(route.request().url()).pathname.replace("/admin/api/backup", "");
    if (route.request().method() === "POST") return post(route, path);
    if (path === "/jobs") {
      const rows = [state.active && { ...fixture.latest, ...state.active, finished_at: null }, state.finished].filter(Boolean);
      return route.fulfill({ json: { backups: rows, total: rows.length, page: 1, page_size: 20 } });
    }
    if (path.endsWith("/log")) return route.fulfill({ json: { lines: [{ attempt: 1, text: "backup started" }] } });
    return route.fulfill({ json: detail(path.split("/")[2]!) });
  };
  // Each connection carries the current view and closes; the browser reconnects at once.
  await page.route("**/v1/admin/backup/events", (route) => route.fulfill({
    contentType: "text/event-stream", headers: { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" },
    body: `retry: 150\nevent: view\ndata: ${JSON.stringify(view())}\n\n`,
  }));
  return { state, patch, finish };
}

const status = (page: Page) => page.getByRole("region", { name: /^(Uploading|Running|Paused|Verifying|Preparing|The last backup|No backup)/ });
const accessible = async (page: Page) => expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

test("a backup runs, survives a refresh, pauses, resumes and completes", async ({ page }, testInfo) => {
  const service = await backupService(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/admin/backup");
  await page.getByRole("button", { name: "Back up now" }).click();
  await expect(page.getByRole("dialog", { name: "Back up now" })).toContainText("Ready to back up.");
  await accessible(page);
  await page.getByRole("button", { name: "Start backup" }).click();
  const progress = page.getByRole("progressbar", { name: "Backup progress" });
  await expect(progress).toHaveAttribute("aria-valuenow", "5");
  expect(service.state.starts).toBe(1);
  await expect(page.getByRole("button", { name: "Back up now" })).toBeDisabled();

  service.patch({ stage: "UPLOADING", overall_progress: 0.42 });
  await expect(progress).toHaveAttribute("aria-valuenow", "42");
  await accessible(page);
  await page.screenshot({ path: testInfo.outputPath("backup-live.png"), fullPage: true });
  await page.reload();
  await expect(progress).toHaveAttribute("aria-valuenow", "42");

  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("sent again when you resume");
  await page.getByRole("button", { name: "Pause backup" }).click();
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible();

  service.patch({ stage: "VERIFYING", overall_progress: 0.9999 });
  await expect(progress).toHaveAttribute("aria-valuenow", "99");
  service.finish("COMPLETED");
  await expect(status(page)).toContainText("The last backup completed");
  await page.getByRole("button", { name: "View details" }).click();
  await expect(page.getByRole("dialog", { name: "Backup details" })).toContainText("Restored into a separate test database");
  await page.getByText("View logs").click();
  await expect(page.getByLabel("Backup log")).toContainText("backup started");
  await accessible(page);
});

test("a backup is cancelled only after confirmation", async ({ page }) => {
  await backupService(page);
  await page.goto("/admin/backup");
  await page.getByRole("button", { name: "Back up now" }).click();
  await page.getByRole("button", { name: "Start backup" }).click();
  await page.getByRole("button", { name: "Cancel", exact: true }).press("Enter");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("progressbar")).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel", exact: true })).toBeFocused();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.getByRole("button", { name: "Cancel backup" }).click();
  await expect(status(page)).toContainText("The last backup was cancelled");
});

test("a failure is explained and can be retried", async ({ page }) => {
  const service = await backupService(page);
  Object.assign(service.state.finished, { state: "FAILED", error_code: "DISCONNECTED", error_message: "The drive was disconnected.", can_retry: true });
  await page.goto("/admin/backup");
  await expect(status(page)).toContainText("The drive was disconnected. Connect the backup drive, then retry.");
  await accessible(page);
  await status(page).getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("progressbar")).toBeVisible();
});

test("the schedule is saved, history is listed and the page fits a narrow screen", async ({ page }) => {
  const service = await backupService(page);
  await page.goto("/admin/backup");
  await expect(page.getByRole("row", { name: /Manual 10000000/ })).toContainText("Verified");
  await page.getByRole("button", { name: "Manage schedule" }).click();
  await page.getByLabel("Repeat").selectOption("CUSTOM");
  await page.getByLabel("Days between backups").fill("2");
  await accessible(page);
  await page.getByRole("button", { name: "Save schedule" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(service.state.settings).toMatchObject({ frequency: "CUSTOM", interval_days: 2 });
  await page.setViewportSize({ width: 320, height: 850 });
  await page.addStyleTag({ content: "p {line-height:1.5!important;margin-bottom:2em!important} * {letter-spacing:.12em!important;word-spacing:.16em!important}" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.emulateMedia({ forcedColors: "active" });
  await expect(page.getByRole("button", { name: "Back up now" })).toBeVisible();
});
