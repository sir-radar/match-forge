import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LifecyclePanel, MaintenancePanel, countdown } from "@/components/storage-lifecycle";
import { parseLifecycle } from "@/lib/storage-management";

const now = Date.parse("2026-11-13T09:00:00Z");
const record = (over: Record<string, unknown>) => ({
  identity_key: "postgres:1:900", resource_class: "TEST_DATABASE", backend: "postgres", location: "1/football_api_test_42",
  owner_kind: "INTEGRATION_HARNESS", identity: {}, owner_ref: { pid: 42, host: "mac" }, created_at: "2026-11-13T01:00:00Z",
  last_activity_at: "2026-11-13T06:00:00Z", completed_at: "2026-11-13T06:00:00Z", completion: "OWNER_EXITED", state: "WAITING",
  eligible_at: "2026-11-13T11:00:00Z", blockers: [], checked_at: "2026-11-13T08:45:00Z", operation_id: null, reclaimed_bytes: null, ...over,
});
const lifecycle = {
  observed_at: "2026-11-13T09:00:00Z", deployed: true, reclaimed_bytes: 2e9,
  policy: { inactivity_seconds: 18000, check_interval_seconds: 900, max_per_run: 10, test_databases: true,
    worktrees: { target_ref: "refs/remotes/origin/main", roots: ["/r/.claude/worktrees"] }, approved_by: "owner", approval_record: "docs/evidence/x.json" },
  resources: [
    record({}),
    record({ identity_key: "git:/r/.git/worktrees/a", resource_class: "WORKTREE", backend: "git", location: "/r/.claude/worktrees/a",
      owner_kind: "WORKTREE_DISCOVERY", owner_ref: { branch: "docs/a" }, state: "BLOCKED", blockers: ["uncommitted or untracked changes"] }),
    record({ identity_key: "fs:1:2", resource_class: "DISPOSABLE_PATH", backend: "filesystem", location: "/r/target", owner_kind: "POLICY_PATH",
      owner_ref: { kind: "BUILD_OUTPUT", consumers: ["cargo", "rustc"] }, state: "ACTIVE", completed_at: null, completion: null, eligible_at: null,
      blockers: ["consumer process running: cargo"] }),
  ],
  events: [{ identity_key: "postgres:1:900", event: "COMPLETED", detail: {}, recorded_at: "2026-11-13T06:00:00Z" }],
  unregistered_test_databases: [{ name: "football_api_test_7", oid: 7, bytes: 1e8 }],
};
const maintenance = { policy: { growth_warning_bytes_per_day: 5e9, max_non_operating_databases: 4, stale_after_days: 30 },
  reports: [{ run_id: "r1", cadence: "DAILY", slot: "2026-11-13", state: "SUCCEEDED", alerts: 1, error: null, started_at: "2026-11-13T00:01:00Z",
    finished_at: "2026-11-13T00:02:00Z", findings: [{ task: "backup", severity: "WARNING", message: "latest verified backup is older than the backup interval" },
      { task: "capacity", severity: "INFO", message: "host free space is above the warning threshold", bytes: 3e11 }] }] };

function api(body: unknown, status = 200) {
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status }))));
}
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("five-hour cleanup", () => {
  it("formats the countdown to the deadline", () => {
    expect(countdown(null, now)).toBe("Not complete");
    expect(countdown("2026-11-13T11:00:00Z", now)).toBe("2 h 0 min");
    expect(countdown("2026-11-13T09:00:30Z", now)).toBe("0 h 1 min");
    expect(countdown("2026-11-13T08:00:00Z", now)).toBe("Due");
  });

  it("shows policy, states, blockers, unregistered databases and the audit trail", async () => {
    vi.spyOn(Date, "now").mockReturnValue(now);
    api(lifecycle);
    render(<LifecyclePanel />);
    const table = await screen.findByRole("table", { name: /five-hour cleanup policy/i });
    const rows = within(table).getAllByRole("row");
    expect(within(rows[1]).getByText("Waiting")).toBeTruthy();
    expect(within(rows[1]).getByText("2 h 0 min")).toBeTruthy();
    expect(within(rows[1]).getByText("Test run 42 on mac")).toBeTruthy();
    expect(within(rows[2]).getByText("Blocked")).toBeTruthy();
    expect(within(rows[2]).getByText("uncommitted or untracked changes")).toBeTruthy();
    expect(within(rows[3]).getByText("Build output or cache")).toBeTruthy();
    expect(within(rows[3]).getByText("Build output; used by cargo, rustc")).toBeTruthy();
    expect(within(rows[3]).getByText("consumer process running: cargo")).toBeTruthy();
    expect(screen.getByText(/after 5 hours without activity/)).toBeTruthy();
    expect(screen.getByText(/football_api_test_7/)).toBeTruthy();
    fireEvent.click(screen.getByText(/Audit trail/));
    expect(screen.getByText("COMPLETED")).toBeTruthy();
  });

  it("shows the deployment window, latest scheduled check and protected resources", async () => {
    api({ ...lifecycle, policy: { ...lifecycle.policy, released_inactivity_seconds: 900 }, released_pulls: 3,
      last_run: { checked_at: "2026-11-13T08:45:00Z", tracked: 4, eligible: 2, deleted: 1, failed: 1, reclaimed_bytes: 5e8,
        dry_run: false, error: "Docker is unavailable" },
      protected: [{ name: "Docker Compose project football-forecasting", reason: "Operating services and their volumes" }] });
    render(<LifecyclePanel />);
    expect(await screen.findByText(/15-minute inactivity window.*3 deployed pull requests/)).toBeTruthy();
    expect(screen.getByText(/4 tracked, 2 eligible/)).toHaveTextContent("1 deleted, 1 failed, 500 MB reclaimed");
    expect(screen.getByText(/Check stopped.*Docker is unavailable/)).toBeTruthy();
    fireEvent.click(screen.getByText("Always protected (1)"));
    expect(screen.getByText("Docker Compose project football-forecasting")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("distinguishes an unreported check from a disabled deployment window", async () => {
    api({ ...lifecycle, released_pulls: 0, last_run: null });
    render(<LifecyclePanel />);
    expect(await screen.findByText(/shorter deployment cleanup window is off.*0 deployed pull requests/)).toBeTruthy();
    expect(screen.getByText(/No scheduled check reported/)).toBeTruthy();
  });

  it("rejects malformed deployment and protection data", () => {
    expect(() => parseLifecycle({ ...lifecycle, released_pulls: -1 })).toThrow("Invalid cleanup count");
    expect(() => parseLifecycle({ ...lifecycle, protected: [{ name: "/r/.git", reason: 7 }] })).toThrow("Invalid storage text");
  });

  it("says nothing is deleted before the migration is deployed", async () => {
    api({ ...lifecycle, deployed: false });
    render(<LifecyclePanel />);
    expect(await screen.findByText(/has not been deployed/)).toBeTruthy();
  });

  it("rejects an unknown lifecycle state", () => {
    expect(() => parseLifecycle({ ...lifecycle, resources: [record({ state: "PURGED" })] })).toThrow("Invalid lifecycle state");
  });

  it("offers retry when the request fails", async () => {
    api({ error: "Storage management migration has not been deployed." }, 409);
    render(<LifecyclePanel />);
    expect((await screen.findByRole("alert")).textContent).toContain("migration has not been deployed");
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });
});

describe("maintenance reports", () => {
  it("lists findings with alert severity", async () => {
    api(maintenance);
    render(<MaintenancePanel />);
    expect(await screen.findByText("Daily report 2026-11-13")).toBeTruthy();
    expect(screen.getByText("1 alert")).toBeTruthy();
    expect(screen.getByText(/WARNING: backup/)).toBeTruthy();
    expect(screen.getByText(/Reports never delete anything/)).toBeTruthy();
  });
});

const item = (over: Record<string, unknown>) => ({ identity_key: "postgres:1:901", resource_class: "TEST_DATABASE", location: "1/football_storage_test_9",
  state: "ELIGIBLE", estimated_bytes: 3e9, eligible_at: "2026-11-13T08:00:00Z", reasons: [], ...over });
const dryPlan = { run_id: 7, trigger: "MANUAL_DRY_RUN", dry_run: true, planned_at: "2026-11-13T09:00:00Z", finished_at: "2026-11-13T09:00:05Z",
  host_free_bytes: 5e10, pressure: true, pressure_free_bytes_below: 1e11, order: "LARGEST_FIRST", limit: 5, tracked: 3,
  selected: [item({ outcome: "WOULD_DELETE" }), item({ identity_key: "fs:1:2", resource_class: "DISPOSABLE_PATH", location: "/r/target", estimated_bytes: null, outcome: "WOULD_DELETE" })],
  deferred: [item({ identity_key: "fs:1:9", location: "/r/deferred" })], excluded: [item({ identity_key: "git:/r/.git/worktrees/a", resource_class: "WORKTREE", location: "/r/.claude/worktrees/a", state: "BLOCKED",
    estimated_bytes: 2e9, reasons: ["ignored files that may be unique task evidence: .local/logs/"] })],
  excluded_count: 1, estimated_bytes: 3e9, unestimated_count: 1, deleted: 0, failed: 0, reclaimed_bytes: 0 };
const executed = { ...dryPlan, run_id: 6, trigger: "SCHEDULED", dry_run: false, pressure: false, order: "IDENTITY", planned_at: "2026-11-13T08:00:00Z",
  selected: [item({ outcome: "DELETED", reclaimed_bytes: 2.5e9 })], excluded: [], excluded_count: 4, unestimated_count: 0, deleted: 1, reclaimed_bytes: 2.5e9 };

describe("automatic cleanup plan", () => {
  it("shows the latest plan with estimates, exclusion reasons, pressure and run history", async () => {
    api({ ...lifecycle, runs: [dryPlan, executed], dry_run_running: false,
      policy: { ...lifecycle.policy, pressure: { free_bytes_below: 1e11, max_per_run: 5 } } });
    render(<LifecyclePanel />);
    const plan = await screen.findByRole("table", { name: /selected by this plan/i });
    const rows = within(plan).getAllByRole("row");
    expect(within(rows[1]).getByText("Would delete")).toBeTruthy();
    expect(within(rows[2]).getByText("Measured at deletion")).toBeTruthy();
    expect(screen.getByText(/would delete 2 resources, estimated 3 GB plus 1 not measured yet/)).toBeTruthy();
    expect(screen.getByText(/Deferred to a later check.*\/r\/deferred/)).toBeTruthy();
    expect(screen.getByText(/below the 100 GB pressure threshold: largest first, up to 5 per check/)).toBeTruthy();
    expect(screen.getByText("ignored files that may be unique task evidence: .local/logs/")).toBeTruthy();
    expect(screen.getByText(/eligibility rules do not change/)).toBeTruthy();
    const history = screen.getByRole("table", { name: /cleanup runs and dry runs/i });
    const runs = within(history).getAllByRole("row");
    expect(within(runs[1]).getByText("Manual dry run")).toBeTruthy();
    expect(within(runs[2]).getByText("Scheduled cleanup")).toBeTruthy();
    expect(within(runs[2]).getByText("1 / 0")).toBeTruthy();
    fireEvent.click(within(runs[2]).getByRole("button", { name: "View plan" }));
    expect(await screen.findByText("Deleted")).toBeTruthy();
    expect(screen.getByText(/4 other tracked resources were not eligible/)).toBeTruthy();
  });

  it("runs a dry run on request and reports that nothing was deleted", async () => {
    const calls: { url: string; method: string }[] = [];
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET" });
      const body = url.endsWith("/lifecycle/dry-run") ? { state: "COMPLETE", plan: dryPlan } : { ...lifecycle, runs: [], dry_run_running: false };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }));
    render(<LifecyclePanel />);
    expect(await screen.findByText(/No plan yet/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Run dry run" }));
    expect(await screen.findByText("Dry run finished. Nothing was deleted.")).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/v1/admin/storage/lifecycle/dry-run") && c.method === "POST")).toBe(true);
    expect(screen.getAllByText("Would delete").length).toBe(2);
  });

  it("explains a dry run that outlasts the response", async () => {
    vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(new Response(JSON.stringify(
      url.endsWith("/lifecycle/dry-run") ? { state: "RUNNING" } : { ...lifecycle, runs: [], dry_run_running: false }), { status: url.endsWith("dry-run") ? 202 : 200 }))));
    render(<LifecyclePanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Run dry run" }));
    expect(await screen.findByText(/still running/)).toBeTruthy();
  });
});
