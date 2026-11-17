import { act, render, screen } from "@testing-library/react";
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

  it("explains when automated releases are not installed", () => {
    render(<ReleaseAdmin initial={parseReleaseView({ installed: false, message: "The release agent is not installed for this API.", serving_commit: "", serving_matches: false, running: null, previous: null, latest_merged: null, releases: [], agent: { last_cycle_at: "", remote: "", message: "", health: "STALE" }, recovery: { pitr: "", wal_rate_bytes_per_day: null } })} createSource={() => fakeSource().source} />);
    expect(screen.getByText("The release agent is not installed for this API.")).toBeVisible();
  });
});
