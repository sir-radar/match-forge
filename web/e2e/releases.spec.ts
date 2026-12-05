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


test("shows the actual release target and the coalesced pull requests", async ({ page, request }) => {
  const api = `http://127.0.0.1:${process.env.MOCK_ADMIN_PORT ?? "58097"}`;
  const snapshot = await request.get(`${api}/v1/admin/releases?page=1`, {
    headers: { Origin: `http://127.0.0.1:${process.env.PLAYWRIGHT_WEB_PORT ?? "3009"}` },
  });
  expect(snapshot.ok()).toBeTruthy();
  const initial = await snapshot.json();
  const makePull = (number: number) => ({ number, url: `https://github.com/example/repo/pull/${number}` });
  const ci = { run_id: 123, attempt: 1, checked_at: initial.updated_at };
  const target = {
    ...initial.releases[0], sha: "a".repeat(40), state: "BACKING_UP", step: "BACKUP",
    pull_request: makePull(360), step_started_at: initial.updated_at,
  };
  const latest = {
    ...initial.releases[1], sha: "b".repeat(40), state: "CI_PENDING", step: "CI",
    pull_request: makePull(363), retry_action: undefined, outcome: undefined,
  };
  const waiting = {
    ...initial, latest_merged: latest,
    agent: { ...initial.agent, activity: "WORKING" },
    queue: {
      target, blocked_on: latest, pending: 3, oldest_detected_at: "2026-11-17T09:00:00Z",
      last_failure: initial.releases[1],
    },
  };
  const deployed = {
    ...target, state: "SUCCEEDED", step: "VERIFY", outcome: "Health verified.",
    included_merges: [
      { sha: "c".repeat(40), pull_request: makePull(354), ci_workflow: ci },
      { sha: target.sha, pull_request: target.pull_request, ci_workflow: ci },
    ],
  };
  let current: unknown = waiting;
  await page.route(/\/v1\/admin\/releases\/events\?/, (route) => route.fulfill({
    contentType: "text/event-stream",
    headers: { "Access-Control-Allow-Origin": "*" },
    body: `retry: 500\nevent: release\ndata: ${JSON.stringify(current)}\n\n`,
  }));
  await page.goto("/admin/releases");
  const queue = page.getByRole("region", { name: "Deployment queue" });
  await expect(queue.getByRole("link", { name: "PR #360" })).toBeVisible();
  await expect(queue.getByRole("link", { name: "PR #363" })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Release in progress: aaaaaaaaaaaa/ })).toBeVisible();
  current = {
    ...waiting, latest_merged: deployed, agent: { ...waiting.agent, activity: "WAITING" },
    queue: { ...waiting.queue, target: null, blocked_on: null, pending: 0 },
  };
  const detail = page.getByRole("region", { name: /Latest release/ });
  await expect(detail.getByRole("heading", { name: "Included pull requests" })).toBeVisible();
  await expect(detail.getByRole("link", { name: "PR #354" })).toBeVisible();
  await expect(detail.getByRole("link", { name: "PR #360" })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("keeps a healthy deployment distinct from an unfinished historical backfill", async ({ page, request }) => {
  const api = `http://127.0.0.1:${process.env.MOCK_ADMIN_PORT ?? "58097"}`;
  const snapshot = await request.get(`${api}/v1/admin/releases?page=1`, {
    headers: { Origin: `http://127.0.0.1:${process.env.PLAYWRIGHT_WEB_PORT ?? "3009"}` },
  });
  expect(snapshot.ok()).toBeTruthy();
  const initial = await snapshot.json();
  const operation = {
    id: "contextual-v4", handler: "external-contextual-backfill@1", classification: "APPROVAL_REQUIRED",
    purpose: "Historical V4 backfill", environment: "operating", database: "football",
    source_pr: 369, merge_sha: initial.latest_merged.sha, depends_on: [], status: "WAITING_FOR_APPROVAL",
    processed: 25, remaining: 133, pause_action: "PAUSE",
  };
  const record = {
    ...initial.latest_merged, service_deployed_at: initial.updated_at, rollout_state: "SERVICE_DEPLOYED",
    operations: [operation],
  };
  const data = {
    ...initial, latest_merged: record, releases: [record, ...initial.releases.slice(1)],
    active_operations: [operation],
  };
  await page.route(/\/v1\/admin\/releases\/events\?/, (route) => route.fulfill({
    contentType: "text/event-stream",
    headers: { "Access-Control-Allow-Origin": "*" },
    body: `event: release\ndata: ${JSON.stringify(data)}\n\n`,
  }));
  await page.goto("/admin/releases");
  const detail = page.getByRole("region", { name: /Latest release/ });
  await expect(detail.getByText(/Healthy at/)).toBeVisible();
  await expect(detail.getByText(/0 of 1 completed/)).toBeVisible();
  const queue = page.getByRole("region", { name: "Outstanding post-deployment operations" });
  const operationSummary = queue.getByText("Historical V4 backfill · Waiting for owner approval");
  await operationSummary.focus();
  await operationSummary.press("Enter");
  await expect(queue.getByText("Required before mutation")).toBeVisible();
  await expect(queue.getByText("133", { exact: true })).toBeVisible();
  await expect(queue.getByRole("button", { name: /Retry operation/ })).toHaveCount(0);
  await expect(queue.getByText("25 processed · 133 remaining (15%)")).toBeVisible();
  const pause = queue.getByRole("button", { name: "Pause operation contextual-v4" });
  await pause.focus();
  await pause.press("Enter");
  await expect(queue.getByText("The worker pauses it after its current step.")).toBeVisible();
  await expect(queue.getByRole("button", { name: "Pause requested operation contextual-v4" })).toBeDisabled();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("pauses and resumes deployments from the queue by keyboard", async ({ page }) => {
  await page.route(/\/v1\/admin\/releases\/events\?/, (route) => route.abort());
  await page.goto("/admin/releases");
  const queue = page.getByRole("region", { name: "Deployment queue" });
  const pause = queue.getByRole("button", { name: "Pause deployments" });
  await pause.focus();
  await pause.press("Enter");
  await expect(queue.getByRole("status")).toContainText("Deployments paused");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  const resume = queue.getByRole("button", { name: "Resume deployments" });
  await resume.focus();
  await resume.press("Enter");
  await expect(queue.getByRole("status")).toContainText("Automatic deployments enabled");
});

test("reviews and approves a stale resume by keyboard", async ({ page, request }) => {
  const api = `http://127.0.0.1:${process.env.MOCK_ADMIN_PORT ?? "58097"}`;
  const snapshot = await request.get(`${api}/v1/admin/releases?page=1`, {
    headers: { Origin: `http://127.0.0.1:${process.env.PLAYWRIGHT_WEB_PORT ?? "3009"}` },
  });
  expect(snapshot.ok()).toBeTruthy();
  const initial = await snapshot.json();
  const reviewID = "f".repeat(64);
  const operation = {
    id: "demo-replay", handler: "external-fixture-reconciliation@1", classification: "AUTOMATIC",
    purpose: "Review the saved replay", environment: "operating", database: "football",
    source_pr: 705, merge_sha: initial.latest_merged.sha, depends_on: [], status: "BLOCKED",
    processed: 325, remaining: 59,
    resume_review: { state: "REVIEW_REQUIRED", serving_sha: initial.running.sha, review_id: reviewID,
      changes: [{ path: "scripts/release_operation_worker.py", before: "100644 old", after: "100644 new" }],
      missing_migrations: [], unexpected_migrations: [] },
  };
  await page.route(/\/v1\/admin\/releases\/events\?/, (route) => route.fulfill({
    contentType: "text/event-stream",
    headers: { "Access-Control-Allow-Origin": "*" },
    body: `event: release\ndata: ${JSON.stringify({ ...initial, active_operations: [operation] })}\n\n`,
  }));
  await page.route("**/admin/api/owner-session", (route) => route.fulfill({
    json: { expires_at: new Date(Date.now() + 600_000).toISOString() },
  }));
  await page.route("**/admin/api/releases/operations/resume-review", async (route) => {
    expect(route.request().postDataJSON()).toEqual({
      operation_id: operation.id, review_id: reviewID, reason: "Verified the reviewed worker diff",
    });
    await route.fulfill({ status: 202, json: { review_id: reviewID } });
  });
  await page.goto("/admin/releases");
  const queue = page.getByRole("region", { name: "Outstanding post-deployment operations" });
  const review = queue.getByText("Review required", { exact: true });
  await review.focus();
  await review.press("Enter");
  await expect(queue.getByText("scripts/release_operation_worker.py")).toBeVisible();
  await expect(queue.getByText(/325 processed · 59 remaining/)).toBeVisible();
  await queue.getByLabel("Compatibility evidence").fill("Verified the reviewed worker diff");
  const action = queue.getByRole("button", { name: "Review & Refresh Resume" });
  await action.focus();
  await action.press("Enter");
  await queue.getByLabel("Owner credential").fill("test-credential");
  page.once("dialog", (dialog) => dialog.accept());
  await queue.getByRole("button", { name: "Unlock & Review & Refresh Resume" }).press("Enter");
  await expect(queue.getByText("Approval recorded. The worker will recheck it before resuming.")).toBeVisible();
  // The title is set after hydration; on slow mobile runs axe could read the page first.
  await expect(page).toHaveTitle("Releases · MatchForge");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
