import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ReleaseAdmin } from "@/components/release-admin";
import { parseReleaseView, type ReleaseView } from "@/lib/releases";

const serving = "a".repeat(40), next = "b".repeat(40);
const gates = { ci: "PASS", backup: "BLOCKED", migration: "PENDING", service: "PENDING", recovery: "PENDING" };
const blocked = { release_id: "r2", sha: next, kind: "MERGE", state: "BLOCKED", step: "BACKUP", attempts: 0, discovered_at: "2026-11-17T10:00:00Z", gates, risk: "MODERATE", blocked_reason: "No independent backup destination is available.", pull_request: { number: 301, url: "https://github.com/example/repo/pull/301" } };
const view = (): ReleaseView => parseReleaseView({
  installed: true, serving_commit: serving, serving_matches: true, updated_at: "2026-11-17T10:00:00Z",
  running: { sha: serving, release_id: "r1", verified: true, migration_version: 202611190400, deployed_at: "2026-11-17T09:00:00Z" },
  previous: null, latest_merged: blocked, releases: [blocked],
  agent: { last_cycle_at: "2026-11-17T10:00:00Z", remote: "AVAILABLE", message: "", health: "CURRENT" },
  recovery: { pitr: "DISABLED", wal_rate_bytes_per_day: 3_790_000_000, governed_point: { snapshot_id: "c".repeat(64), scope: "GOVERNED_SCOPE", captured_at: "2026-11-12T19:18:53Z", verified_at: "2026-11-12T20:23:16Z", excluded_dependencies: 159 } },
});

type Listener = (event: MessageEvent<string>) => void;
function fakeSource() {
  const listeners: Record<string, Listener> = {};
  const source = { addEventListener: vi.fn((name: string, listener: Listener) => { listeners[name] = listener; }), close: vi.fn() };
  return { source: source as unknown as Pick<EventSource, "addEventListener" | "close">, emit: (data: unknown) => listeners.release?.({ data: JSON.stringify(data) } as MessageEvent<string>) };
}

describe("release Admin", () => {
  it("shows the running build, blocked gates, recovery readiness and history without any release control", () => {
    const { source } = fakeSource();
    render(<ReleaseAdmin initial={view()} createSource={() => source} />);
    expect(screen.getByText(/matches the deployed release/)).toBeVisible();
    expect(screen.getByRole("heading", { name: `Release in progress: ${next.slice(0, 12)}` })).toBeVisible();
    expect(screen.getAllByText("No independent backup destination is available.", { exact: false }).length).toBeGreaterThan(0);
    expect(screen.getByText(/159 documented exclusions/)).toBeVisible();
    expect(screen.getByText("3.79 GB per day")).toBeVisible();
    expect(screen.getByRole("link", { name: "PR #301" })).toHaveAttribute("href", blocked.pull_request.url);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("applies server-sent updates and reports incompatible ones", () => {
    const { source, emit } = fakeSource();
    render(<ReleaseAdmin initial={view()} createSource={() => source} />);
    const succeeded = { ...blocked, state: "SUCCEEDED", blocked_reason: null, outcome: "Health, readiness and running commit verified.", gates: { ...gates, backup: "PASS", migration: "PASS", service: "PASS" } };
    act(() => emit({ ...view(), serving_commit: next, running: { ...view().running, sha: next }, latest_merged: succeeded, releases: [succeeded] }));
    expect(screen.queryByRole("heading", { name: /Release in progress/ })).toBeNull();
    expect(screen.getByText("Health, readiness and running commit verified.")).toBeVisible();
    act(() => emit({ installed: "yes" }));
    expect(screen.getByRole("alert")).toHaveTextContent("incompatible");
  });

  it("shows the internal backup store, its limits and a disconnected copy drive that does not block", () => {
    const backups = { observed_at: "2026-11-17T10:00:00Z", activity: "IDLE", message: "", copies: { ntc: "WAITING_FOR_DESTINATION" }, destinations: [
      { name: "internal-ssd", kind: "LOCAL_REPOSITORY", role: "PRIMARY", available: true, reason: null, points: 3, latest_point: { snapshot_id: "d".repeat(64), kind: "SCHEDULED", captured_at: "2026-11-17T09:00:00Z", verified_at: "2026-11-17T09:10:00Z", bytes: 1, restore_rehearsal: "PASS" },
        repository_bytes: 5_000_000_000, free_bytes: 90_000_000_000, max_repository_bytes: 60_000_000_000, min_free_bytes: 40_000_000_000, keep_last: 7, keep_daily: 14, keep_weekly: 8,
        protects_against: ["DATABASE_CORRUPTION", "OPERATIONAL_MISTAKE"], does_not_protect_against: ["DISK_FAILURE", "DEVICE_LOSS"] },
      { name: "ntc", kind: "ENROLLED_DRIVE", role: "COPY", available: false, reason: "ntc: DISCONNECTED", points: 0 },
    ] };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), backups })} createSource={() => fakeSource().source} />);
    expect(screen.getByText(/5 GB of 60 GB allocation/)).toBeVisible();
    expect(screen.getByText(/restore rehearsal pass/)).toBeVisible();
    expect(screen.getByText(/not against disk failure and device loss/)).toBeVisible();
    expect(screen.getByText(/releases continue; copies catch up/)).toBeVisible();
    expect(screen.getByText(/waiting for the drive/)).toBeVisible();
  });

  it("clears selected build caches only after confirmation and shows the queued request", async () => {
    const build_cache = { root: "/r/.cache", observed_at: "2026-11-17T14:00:00Z", pending: null, entries: [
      { name: "uv", bytes: 817_000_000 }, { name: "go-build", bytes: 331_000_000 }, { name: "go-modules", bytes: 64_000_000 }, { name: "cargo-target", bytes: 336_000_000 },
    ] };
    const requestPrune = vi.fn(async () => ({ ok: true as const, request: { request_id: "abc", requested_at: "2026-11-17T14:01:00Z", caches: ["cargo-target" as const] } }));
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), build_cache })} createSource={() => fakeSource().source} requestPrune={requestPrune} />);
    expect(screen.getByText(/1.55 GB in total/)).toBeVisible();
    const clear = screen.getByRole("button", { name: "Clear selected caches" });
    expect(clear).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: /Rust build output/ }));
    fireEvent.click(clear);
    expect(requestPrune).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm clear" }));
    await waitFor(() => expect(requestPrune).toHaveBeenCalledWith(["cargo-target"]));
    expect(await screen.findByText(/Rust build output \(Cargo\) is queued/)).toBeVisible();
    expect(screen.getByRole("checkbox", { name: /Python packages/ })).toBeDisabled();
  });

  it("reports a refused prune request and the last result", async () => {
    const build_cache = { root: "/r/.cache", observed_at: "2026-11-17T14:00:00Z", pending: null, entries: [{ name: "uv", bytes: 1_000_000_000 }],
      last_prune: { request_id: "old", requested_at: "2026-11-17T13:00:00Z", caches: ["uv"], status: "SUCCEEDED", detail: "", cleared: ["uv"], freed_bytes: 2_000_000_000, started_at: "2026-11-17T13:01:00Z", finished_at: "2026-11-17T13:01:05Z" } };
    const requestPrune = vi.fn(async () => ({ ok: false as const, error: "A prune request is already waiting for the release agent." }));
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), build_cache })} createSource={() => fakeSource().source} requestPrune={requestPrune} />);
    expect(screen.getByText(/2 GB freed/)).toBeVisible();
    fireEvent.click(screen.getByRole("checkbox", { name: /Python packages/ }));
    fireEvent.click(screen.getByRole("button", { name: "Clear selected caches" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm clear" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already waiting");
  });

  it("explains when automated releases are not installed", () => {
    render(<ReleaseAdmin initial={parseReleaseView({ installed: false, message: "The release agent is not installed for this API.", serving_commit: "", serving_matches: false, running: null, previous: null, latest_merged: null, releases: [], agent: { last_cycle_at: "", remote: "", message: "", health: "STALE" }, recovery: { pitr: "", wal_rate_bytes_per_day: null } })} createSource={() => fakeSource().source} />);
    expect(screen.getByText("The release agent is not installed for this API.")).toBeVisible();
  });
});
