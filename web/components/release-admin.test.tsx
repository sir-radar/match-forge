import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";
import { ReleaseAdmin } from "@/components/release-admin";
import { parseReleaseView, type ReleaseView } from "@/lib/releases";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

const serving = "a".repeat(40), next = "b".repeat(40);
const gates = { ci: "PASS", backup: "BLOCKED", migration: "PENDING", service: "PENDING", recovery: "PENDING" };
const blocked = { release_id: "r2", sha: next, kind: "MERGE", state: "BLOCKED", step: "BACKUP", attempts: 0, discovered_at: "2026-11-17T10:00:00Z", gates, risk: "MODERATE", blocked_reason: "No independent backup destination is available.", pull_request: { number: 301, url: "https://github.com/example/repo/pull/301" } };
const view = (): ReleaseView => parseReleaseView({
  installed: true, serving_commit: serving, serving_matches: true, updated_at: "2026-11-17T10:00:00Z",
  running: { sha: serving, release_id: "r1", verified: true, migration_version: 202611190400, deployed_at: "2026-11-17T09:00:00Z" },
  previous: null, latest_merged: blocked, releases: [blocked],
  pagination: { page: 1, page_size: 20, total_items: 1, total_pages: 1 },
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
  afterEach(() => vi.unstubAllGlobals());

  it("changes deployment control only after confirmation and accepts later live updates", async () => {
    const { source, emit } = fakeSource();
    const pausedAt = "2026-11-17T10:10:00Z";
    const initial: ReleaseView = { ...view(), deployment_pause: { paused: false },
      queue: { target: blocked, blocked_on: null, pending: 2, last_failure: null } };
    const request = vi.fn()
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(Response.json({ paused: true, paused_at: pausedAt }))
      .mockResolvedValueOnce(Response.json({ paused: false }));
    vi.stubGlobal("fetch", request);
    render(<ReleaseAdmin initial={initial} createSource={() => source} />);
    const pause = screen.getByRole("button", { name: "Pause deployments" });
    fireEvent.click(pause);
    expect(pause).toBeDisabled();
    expect(await screen.findByRole("alert")).toHaveTextContent("The change could not be confirmed");
    expect(pause).toBeEnabled();

    fireEvent.click(pause);
    expect(await screen.findByText("Deployments paused")).toBeVisible();
    expect(request).toHaveBeenLastCalledWith("/admin/api/releases/deployment-pause", expect.objectContaining({ body: '{"paused":true}' }));
    fireEvent.click(screen.getByRole("button", { name: "Resume deployments" }));
    expect(await screen.findByText("Automatic deployments enabled")).toBeVisible();
    expect(request).toHaveBeenLastCalledWith("/admin/api/releases/deployment-pause", expect.objectContaining({ body: '{"paused":false}' }));

    act(() => emit({ ...initial, deployment_pause: { paused: true, paused_at: pausedAt } }));
    expect(screen.getByRole("button", { name: "Resume deployments" })).toBeVisible();
    act(() => emit({ ...initial, deployment_pause: { paused: true } }));
    expect(screen.getByRole("alert")).toHaveTextContent("incompatible");
    expect(screen.getByText("Deployments paused")).toBeVisible();
  });

  it("queues one retry and follows the deployment over the existing release stream", async () => {
    const token = "a".repeat(32);
    const candidate = { ...blocked, state: "FAILED", step: "PREPARE", blocked_reason: null,
      outcome: "Build failed.", retry_action: { token } };
    const initial = { ...view(), latest_merged: candidate, releases: [candidate] };
    const { source, emit } = fakeSource();
    const request = vi.fn(async () => new Response(null, { status: 202 }));
    vi.stubGlobal("fetch", request);
    render(<ReleaseAdmin initial={initial} createSource={() => source} />);
    const retry = screen.getByRole("button", { name: /Retry release/ });
    fireEvent.click(retry);
    fireEvent.click(retry);
    expect(await screen.findByText("Retry queued for the release agent.")).toBeVisible();
    expect(retry).toBeDisabled();
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith("/admin/api/releases/retry", expect.objectContaining({
      body: JSON.stringify({ release_id: candidate.release_id, sha: candidate.sha, request_id: token }),
    }));

    const restarted = { ...candidate, state: "DEPLOYING", step: "DEPLOY", outcome: null,
      retry_action: { reason: "Release in progress." },
      retry: { trigger: "ADMIN", requested_at: "2026-11-17T10:10:00Z", request_id: token },
      ci_workflow: { run_id: 42, attempt: 2, checked_at: "2026-11-17T10:11:00Z" } };
    act(() => emit({ ...initial, latest_merged: restarted, releases: [restarted] }));
    expect(screen.getByText("Deploying · Deploy and restart")).toBeVisible();
    expect(screen.getByText(/CI workflow 42 · attempt 2/)).toBeVisible();
    expect(screen.queryByRole("button", { name: /Retry release/ })).toBeNull();

    const deployed = { ...restarted, state: "SUCCEEDED", step: "VERIFY", outcome: "Health verified." };
    act(() => emit({ ...initial, latest_merged: deployed, releases: [deployed] }));
    expect(screen.getByRole("heading", { name: /Latest release.*Deployed/ })).toBeVisible();
  });

  it("keeps an eligible request retryable after a transport failure", async () => {
    const candidate = { ...blocked, state: "FAILED", step: "PREPARE", blocked_reason: null,
      outcome: "Build failed.", retry_action: { token: "a".repeat(32) } };
    const request = vi.fn().mockRejectedValueOnce(new TypeError("offline")).mockResolvedValueOnce(new Response(null, { status: 202 }));
    vi.stubGlobal("fetch", request);
    render(<ReleaseAdmin initial={{ ...view(), latest_merged: candidate, releases: [candidate] }} createSource={() => fakeSource().source} />);
    const retry = screen.getByRole("button", { name: /Retry release/ });
    fireEvent.click(retry);
    expect(await screen.findByRole("alert")).toHaveTextContent("Retry could not be confirmed");
    expect(retry).toBeEnabled();
    fireEvent.click(retry);
    expect(await screen.findByText("Retry queued for the release agent.")).toBeVisible();
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("shows a blocked backup gate without offering a retry", () => {
    const { source } = fakeSource();
    render(<ReleaseAdmin initial={view()} createSource={() => source} />);
    expect(screen.getByText(/matches the deployed release/)).toBeVisible();
    expect(screen.getByRole("heading", { name: `Release in progress: ${next.slice(0, 12)}` })).toBeVisible();
    expect(screen.getAllByText("No independent backup destination is available.", { exact: false }).length).toBeGreaterThan(0);
    expect(screen.getByText(/159 documented exclusions/)).toBeVisible();
    expect(screen.getByText("3.79 GB per day")).toBeVisible();
    expect(screen.getByRole("link", { name: "PR #301" })).toHaveAttribute("href", blocked.pull_request.url);
    expect(screen.queryByRole("button", { name: /Retry|Pause|Resume|Exempt/ })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Release history pages" })).toBeNull();
  });

  it("shows a 20-release page with links to adjacent pages", () => {
    const releases = Array.from({ length: 20 }, (_, index) => ({ ...blocked, release_id: `new-${index}`, pull_request: null }));
    const { source, emit } = fakeSource();
    const createSource = vi.fn(() => source);
    const initial: ReleaseView = { ...view(), releases, pagination: { page: 2, page_size: 20, total_items: 42, total_pages: 3 } };
    render(<ReleaseAdmin page={2} initial={initial} createSource={createSource} />);
    expect(createSource).toHaveBeenCalledWith(expect.stringMatching(/\/events\?page=2$/));
    const history = within(screen.getByRole("heading", { name: "Release history" }).closest("section")!);
    expect(history.getAllByRole("row")).toHaveLength(21);
    expect(history.getByText("Page 2 of 3")).toBeVisible();
    expect(history.getByRole("link", { name: "Previous" })).toHaveAttribute("href", "/admin/releases?page=1#release-history");
    expect(history.getByRole("link", { name: "Next" })).toHaveAttribute("href", "/admin/releases?page=3#release-history");
    act(() => emit({ ...initial, releases: releases.slice(0, 2), pagination: { page: 2, page_size: 20, total_items: 22, total_pages: 2 } }));
    expect(history.getAllByRole("row")).toHaveLength(3);
    expect(history.getByText("Page 2 of 2")).toBeVisible();
    expect(history.queryByRole("link", { name: "Next" })).toBeNull();
  });

  it("keeps recorded timings and failures available for earlier releases", () => {
    const failed = { ...blocked, release_id: "r1", sha: serving, state: "FAILED", blocked_reason: null, outcome: "Required CI check failed.",
      timings: { PREPARE: 287.9, BACKUP: 0, MIGRATE: 0, DEPLOY: 0, VERIFY: 0 }, duration_seconds: 360 };
    const initial = parseReleaseView({ ...view(), releases: [blocked, failed], pagination: { page: 1, page_size: 20, total_items: 2, total_pages: 1 } });
    render(<ReleaseAdmin initial={initial} createSource={() => fakeSource().source} />);
    const row = within(screen.getByRole("row", { name: new RegExp(serving.slice(0, 12)) }));
    expect(row.getByText("Required CI check failed.")).toBeVisible();
    const summary = row.getByText("Release details", { selector: "summary" });
    const disclosure = summary.closest("details")!;
    expect(disclosure).not.toHaveAttribute("open");
    expect(row.getByText("Build: 4 min 48 s")).not.toBeVisible();
    disclosure.open = true;
    expect(row.getByText("Build: 4 min 48 s")).toBeVisible();
    expect(row.getByText(/Discovery to finish: 6 min 0 s/)).toBeVisible();
  });

  it("shows timings for a reused build and rejects a malformed duration", () => {
    const { source, emit } = fakeSource();
    const initial = view();
    const latest = { ...blocked, build_preparation: { reused: true, stages_seconds: { next_build: 42, artifact_checks: 0 } } };
    render(<ReleaseAdmin initial={initial} createSource={() => source} />);
    expect(screen.queryByRole("heading", { name: "Build preparation" })).toBeNull();
    act(() => emit({ ...initial, latest_merged: latest }));
    expect(screen.getByText("Reused a verified build for this commit.")).toBeVisible();
    expect(screen.getByText("Timings from the original build.")).toBeVisible();
    expect(screen.getByText("Next.js build")).toBeVisible();
    expect(screen.getByText("42 s")).toBeVisible();
    act(() => emit({ ...initial, latest_merged: { ...latest, build_preparation: { reused: true, stages_seconds: { next_build: -1 } } } }));
    expect(screen.getByRole("alert")).toHaveTextContent("incompatible");
    expect(screen.getByText("42 s")).toBeVisible();
  });

  it("shows the running backup phase and measured phases, and the Next.js cache state", () => {
    const { source, emit } = fakeSource();
    const initial = view();
    const progress = { started_at: "2026-11-17T10:00:00Z", phase: "RESTORE_REHEARSAL", phase_started_at: "2026-11-17T10:20:00Z",
      completed: [{ phase: "CLEANUP", seconds: 2.6 }, { phase: "DUMP_AND_UPLOAD", seconds: 935.4 }] };
    const backingUp = { ...blocked, state: "BACKING_UP", blocked_reason: null, step_started_at: "2026-11-17T10:00:00Z", backup_progress: progress,
      build_preparation: { reused: false, stages_seconds: { next_build: 42 }, web_build_cache: "WARM" } };
    render(<ReleaseAdmin initial={initial} createSource={() => source} />);
    act(() => emit({ ...initial, latest_merged: backingUp, releases: [backingUp] }));
    expect(screen.getByText(/Backup phase: Restore rehearsal since/)).toBeVisible();
    expect(screen.getByText("Finished: Stale resource cleanup 2.6 s · Dump and encrypted upload 15 min 35 s")).toBeVisible();
    expect(screen.getByText(/Next.js cache: warm\./)).toBeVisible();
    act(() => emit({ ...initial, latest_merged: { ...backingUp, backup_progress: { ...progress, completed: [{ phase: "CLEANUP", seconds: -1 }] } } }));
    expect(screen.getByRole("alert")).toHaveTextContent("incompatible");
  });

  it("applies server-sent updates and reports incompatible ones", () => {
    const { source, emit } = fakeSource();
    render(<ReleaseAdmin initial={view()} createSource={() => source} />);
    const succeeded = { ...blocked, state: "SUCCEEDED", blocked_reason: null, outcome: "Health, readiness and running commit verified.", gates: { ...gates, backup: "PASS", migration: "PASS", service: "PASS" } };
    act(() => emit({ ...view(), serving_commit: next, running: { ...view().running, sha: next }, latest_merged: succeeded, releases: [succeeded] }));
    expect(screen.queryByRole("heading", { name: /Release in progress/ })).toBeNull();
    expect(screen.getAllByText("Health, readiness and running commit verified.")).toHaveLength(2);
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

  it("names the physical destination and never presents an internal-only point as protected off the Mac", () => {
    const backups = { observed_at: "2026-12-14T10:00:00Z", activity: "IDLE", message: "", copies: { ntc: "PENDING" }, destinations: [
      { name: "internal-ssd", kind: "LOCAL_REPOSITORY", role: "PRIMARY", available: true, reason: null, points: 19,
        location: { path: "/Users/x/Library/Application Support/MatchForge/release-backups/restic", mounted: true, storage: "INTERNAL", volume_name: "Data", volume_uuid: "65B0", filesystem: "apfs", bus: "Apple Fabric", free_bytes: 450_000_000_000, capacity_bytes: 994_000_000_000 } },
      { name: "ntc", kind: "ENROLLED_DRIVE", role: "COPY", available: true, reason: null, points: 71,
        location: { path: "/Volumes/NTC/MatchForgeBackup", mounted: true, storage: "EXTERNAL", volume_name: "NTC", volume_uuid: "988F", filesystem: "exfat", bus: "USB", free_bytes: 600_000_000_000, capacity_bytes: 1_000_000_000_000, expected_volume_uuid: "988F", identity_verified: true } },
    ], copy_status: { ntc: { state: "RETRY_SCHEDULED", detail: "Attempt 2 failed at 2026-12-14T09:00:00Z: ntc: Restic exited 1: Fatal: no space left on device Next attempt at 2026-12-14T10:00:00Z.",
      pending_points: 8, pending_logical_bytes: 575_000_000_000, pending_since: "2026-12-12T21:25:11Z", newest_copied_point: "2026-12-12T11:42:58Z", newest_point_copied: false,
      failures: 2, error: "ntc: Restic exited 1: Fatal: no space left on device", next_attempt_at: "2026-12-14T10:00:00Z" } } };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), backups })} createSource={() => fakeSource().source} />);
    const storage = within(screen.getByRole("region", { name: "Backup storage" }));
    expect(storage.getByText(/internal storage of this Mac, Apple Fabric, apfs/)).toBeVisible();
    expect(storage.getByText(/external drive, USB, exfat/)).toHaveTextContent("identity verified");
    expect(storage.getByText(/exists only on this Mac.s internal disk/)).toBeVisible();
    expect(storage.getByText(/Failed · 8 points not yet copied/)).toBeVisible();
    expect(storage.getByText(/no space left on device Next attempt/)).toBeVisible();
    expect(() => parseReleaseView({ ...view(), backups: { ...backups, copy_status: { ntc: { state: "DUE" } } } })).toThrow("Invalid backup copy status");
  });

  it("reports standby snapshot points and says when releases fall back to the logical backup", () => {
    const destinations = [{ name: "ntc", kind: "ENROLLED_DRIVE", role: "COPY", available: true, reason: null, points: 3 }];
    const physical = { mode: "GATE", standby: { state: "LAGGING", lag_bytes: 300_000_000 },
      newest_verified: { point_id: "p1", state: "VERIFIED", finished_at: "2026-12-14T18:00:00Z", amcheck: "PASS" },
      last_attempt: { point_id: "p2", state: "FAILED", reason: "WAL_MISSING: Restored snapshot lacks WAL 0000001E." },
      real_data_evidence: { point_id: "p1", state: "VERIFIED" }, gate: { open: false, reason: "Standby is LAGGING." } };
    const backups = { observed_at: "2026-12-14T19:00:00Z", activity: "IDLE", message: "", destinations, physical };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), backups })} createSource={() => fakeSource().source} />);
    const points = within(screen.getByRole("group", { name: "Standby snapshot points" }));
    expect(points.getByText(/Releases use the logical backup. Standby is LAGGING./)).toBeVisible();
    expect(points.getByText(/behind · 300,000,000 bytes behind/)).toBeVisible();
    expect(points.getByText(/2026-12-14T18:00:00Z · restored in isolation, pg_amcheck passed/)).toBeVisible();
    expect(points.getByText(/FAILED: WAL_MISSING/)).toBeVisible();
    expect(() => parseReleaseView({ ...view(), backups: { ...backups, physical: { ...physical, mode: "ON" } } })).toThrow("Invalid physical backup status");
  });

  it("hides standby snapshot points while they are off", () => {
    const physical = { mode: "OFF", standby: { state: "NOT_CONFIGURED" }, newest_verified: null, last_attempt: null, real_data_evidence: null, gate: { open: false, reason: "off" } };
    const backups = { observed_at: "2026-12-14T19:00:00Z", activity: "IDLE", message: "", destinations: [], physical };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), backups })} createSource={() => fakeSource().source} />);
    expect(screen.queryByRole("group", { name: "Standby snapshot points" })).toBeNull();
  });

  it("shows an unmounted drive as not mounted rather than describing the internal disk", () => {
    const backups = { observed_at: "2026-12-14T10:00:00Z", activity: "IDLE", message: "", copies: { ntc: "PENDING" }, destinations: [
      { name: "ntc", kind: "ENROLLED_DRIVE", role: "COPY", available: false, reason: "ntc: DISCONNECTED — Connect the enrolled external drive and retry.", points: 0,
        location: { path: "/Volumes/NTC/MatchForgeBackup", mounted: false, storage: "UNKNOWN", expected_volume_uuid: "988F", identity_verified: false } },
    ], copy_status: { ntc: { state: "WAITING_FOR_DESTINATION", detail: "8 verified point(s) exist only on the primary repository.", pending_points: 8, pending_logical_bytes: 1, pending_since: "2026-12-12T21:25:11Z", newest_copied_point: null, newest_point_copied: false } } };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), backups })} createSource={() => fakeSource().source} />);
    const storage = within(screen.getByRole("region", { name: "Backup storage" }));
    expect(storage.getByText("Not mounted")).toBeVisible();
    expect(storage.queryByText(/internal storage of this Mac/)).toBeNull();
    expect(storage.getByText(/Waiting for the drive · 8 points not yet copied/)).toBeVisible();
  });

  it("reports copy progress and recovery over the release event stream", () => {
    const { source, emit } = fakeSource();
    const backups = {
      observed_at: "2026-11-18T10:00:00Z", activity: "IDLE", message: "",
      destinations: [{ name: "ntc", kind: "ENROLLED_DRIVE", role: "COPY", available: true, reason: null, points: 1 }],
      copies: { ntc: "PENDING" },
    };
    render(<ReleaseAdmin initial={{ ...view(), backups }} createSource={() => source} />);
    const storage = within(screen.getByRole("region", { name: "Backup storage" }));
    expect(storage.getByRole("status")).toHaveTextContent("Pending · queued");
    for (const [state, label] of [
      ["RUNNING", "Running · copying and verifying"],
      ["FAILED", "Failed · will retry automatically"],
      ["RUNNING", "Running · copying and verifying"],
      ["COMPLETED", "Completed · copies are current"],
    ]) {
      act(() => emit({ ...view(), backups: { ...backups, copies: { ntc: state } } }));
      expect(storage.getByRole("status")).toHaveTextContent(label);
    }
    act(() => emit({ ...view(), backups: { ...backups, copies: { ntc: 42 } } }));
    expect(screen.getByRole("alert")).toHaveTextContent("incompatible");
    expect(storage.getByRole("status")).toHaveTextContent("Completed · copies are current");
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
    render(<ReleaseAdmin initial={parseReleaseView({ installed: false, message: "The release agent is not installed for this API.", serving_commit: "", serving_matches: false, running: null, previous: null, latest_merged: null, releases: [], pagination: { page: 1, page_size: 20, total_items: 0, total_pages: 0 }, agent: { last_cycle_at: "", remote: "", message: "", health: "STALE" }, recovery: { pitr: "", wal_rate_bytes_per_day: null } })} createSource={() => fakeSource().source} />);
    expect(screen.getByText("The release agent is not installed for this API.")).toBeVisible();
  });

  it("shows a configuration block by variable name only, and migration safety with backup timings", () => {
    const environment = { status: "BLOCKED", checked_at: "2026-11-17T10:00:30Z", scopes: ["build", "runtime"], retry: "Checked again every release cycle (about 60 s).",
      problems: [{ name: "DATABASE_URL", scope: "runtime", problem: "MISSING", services: ["api", "workers"], instruction: "Set DATABASE_URL." }] };
    const waiting = { ...blocked, state: "BLOCKED_ENVIRONMENT", step: "ASSESS", blocked_reason: "Configuration needed before release: DATABASE_URL.", environment,
      added_migrations: [202611200300], backup_requirement: "VERIFIED_CHECKSUM", rollback: "APPLICATION_ROLLBACK",
      migration_effects: { "202611200300": { effect: "BEHAVIOR_CHANGE", previous_build_compatible: true, reason: "Adds WHEN guards to re-queue triggers." } },
      migration_analysis: { "202611200300": { detected_effect: "BEHAVIOR_CHANGE", immediate_data_change: false, runtime_behavior_change: true, findings: [] } },
      timings: { PREPARE: 312.4, ASSESS: 2.1 } };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), latest_merged: waiting, releases: [waiting] })} createSource={() => fakeSource().source} />);
    expect(screen.getAllByText(/Waiting for configuration/).length).toBeGreaterThan(0);
    expect(screen.getByText(/the previous release keeps serving/)).toBeVisible();
    expect(screen.getByText("DATABASE_URL", { selector: "code" })).toBeVisible();
    expect(screen.getByText(/affects api, workers — Set DATABASE_URL\./)).toBeVisible();
    expect(screen.getByText(/values are never shown here/)).toBeVisible();
    expect(screen.getByText(/declared Changes future writes · detected Changes future writes/)).toBeVisible();
    expect(screen.getByText(/no rows change while migrating/)).toBeVisible();
    expect(screen.getByText(/Backup policy: verified checksum ·/)).toBeVisible();
    expect(screen.getByText("Build: 5 min 12 s")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Retry|Pause|Resume|Exempt/ })).toBeNull();
  });

  it("tells targeted points from complete ones and shows what each rehearsal proved", () => {
    const base = { destination: "internal-ssd", scope_note: "", captured_at: "2026-12-15T08:00:00Z", verified_at: "2026-12-15T08:02:00Z", bytes: 52_000_000 };
    const targeted = { ...base, snapshot_id: "a".repeat(64), scope: "TARGETED_TABLES", target_tables: ["football.fixtures", "football.teams", "public.goose_db_version"],
      restore_rehearsal: { status: "PASS", duration_seconds: 41, mode: "TARGETED_DATA_INTO_SCHEMA", sequences_checked: 2, foreign_keys_checked: 1, views_checked: 3 },
      timings: { dump_and_upload_seconds: 12, checksum_read_seconds: 3, rehearsal_restore_seconds: 20 } };
    const latest = { ...blocked, state: "SUCCEEDED", blocked_reason: null, outcome: "Started and verified API and web.", added_migrations: [202612150100], backup_requirement: "TARGETED_OR_REUSED",
      backup_point: targeted, restore_comparison: { status: "NO_COMPARABLE_BASELINE", current: { sha: next, bytes: base.bytes, seconds: 41 } } };
    const legacy = { ...latest, release_id: "r1", sha: "d".repeat(40), backup_point: { ...targeted, snapshot_id: "b".repeat(64), target_tables: ["football.fixtures"], restore_rehearsal: null }, restore_comparison: { status: "CURRENT_UNAVAILABLE" } };
    const complete = { ...latest, release_id: "r0", sha: "c".repeat(40), backup_point: { ...base, snapshot_id: "c".repeat(64), scope: "DATABASE_ONLY", restore_rehearsal: { status: "PASS", duration_seconds: 700 } }, restore_comparison: { status: "CURRENT_UNAVAILABLE" } };
    render(<ReleaseAdmin initial={parseReleaseView({ ...view(), latest_merged: latest, releases: [legacy, complete], pagination: { page: 1, page_size: 20, total_items: 2, total_pages: 1 } })} createSource={() => fakeSource().source} />);
    const details = within(screen.getByRole("region", { name: /Latest release/ }));
    expect(details.getByText(/Targeted · 3 tables · Restore rehearsal passed/)).toHaveTextContent("football.fixtures, football.teams, public.goose_db_version");
    expect(details.getByText(/A complete point is still needed to recover the whole database/)).toBeVisible();
    expect(details.getByText(/2 owned sequence\(s\), 1 foreign key\(s\), 3 dependent view\(s\)/)).toBeVisible();
    expect(details.getByText(/41 s · Targeted rows restored into the operating schema/)).toBeVisible();
    expect(screen.getAllByText("Targeted · 1 table · Restore not rehearsed").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Complete · whole database · Restore rehearsal passed").length).toBeGreaterThan(0);
  });

  it("shows the server comparison on another page and updates it over SSE", () => {
    const point = { destination: "internal-ssd", snapshot_id: "e".repeat(64), scope: "DATABASE_ONLY", scope_note: "", captured_at: "2026-11-17T15:06:50Z", verified_at: "2026-11-17T15:16:32Z", bytes: 30_341_515_266 };
    const comparison = {
      status: "COMPARABLE",
      previous: { sha: "c".repeat(40), bytes: 30_000_000_000, seconds: 1240.9 },
      current: { sha: next, bytes: point.bytes, seconds: 400, mode: "STAGED_PARALLEL", jobs: 4 },
      improvement_percent: 67.765,
    };
    const restored = { ...blocked, state: "SUCCEEDED", blocked_reason: null, outcome: "Started and verified API and web.", added_migrations: [202611200400], backup_requirement: "VERIFIED_RESTORE", timings: { BACKUP: 900 },
      backup_point: { ...point, restore_rehearsal: { status: "PASS", duration_seconds: 400, mode: "STAGED_PARALLEL", jobs: 4 },
        timings: { dump_and_upload_seconds: 300, stage_and_checksum_seconds: 250, archive_list_seconds: 0.6, restore_seconds: 400, cleanup_seconds: 0, retention_and_copy_seconds: 9.2 } },
      restore_comparison: comparison,
    };
    const older = { ...restored, release_id: "r1", sha: "d".repeat(40), outcome: "Earlier release verified.", restore_comparison: { status: "NO_COMPARABLE_BASELINE", current: { ...comparison.current, sha: "d".repeat(40) } } };
    const page = { ...view(), latest_merged: restored, releases: [older], pagination: { page: 2, page_size: 20, total_items: 21, total_pages: 2 } };
    const { source, emit } = fakeSource();
    render(<ReleaseAdmin page={2} initial={parseReleaseView(page)} createSource={() => source} />);
    const details = within(screen.getByRole("region", { name: /Latest release/ }));
    expect(details.getByText(/6 min 40 s · Staged archive, parallel restore · 4 workers/)).toBeVisible();
    expect(details.getByText(/4 min 10 s · one read, staged for restore/)).toBeVisible();
    expect(details.getByText("0.6 s")).toBeVisible();
    expect(details.getByText("Staging and stale resource cleanup").nextElementSibling).toHaveTextContent("0 s");
    expect(details.getByText("Retention and backup copies").nextElementSibling).toHaveTextContent("9.2 s");
    expect(screen.getByText(/20 min 41 s previously/)).toHaveTextContent("67.8% faster");
    expect(screen.getByText("No earlier verified rehearsal with the same backup scope.")).toBeVisible();
    expect(screen.getByText("Started and verified API and web.")).toBeVisible();

    const slower = { ...comparison, previous: { ...comparison.previous, seconds: 320 }, improvement_percent: -25 };
    act(() => emit({ ...page, latest_merged: { ...restored, restore_comparison: slower } }));
    expect(screen.getByText(/5 min 20 s previously/)).toHaveTextContent("25% slower");
    act(() => emit({ ...page, latest_merged: { ...restored, restore_comparison: { ...slower, improvement_percent: null } } }));
    expect(screen.getByRole("alert")).toHaveTextContent("incompatible record");
    expect(screen.getByText(/5 min 20 s previously/)).toHaveTextContent("25% slower");

    act(() => emit({ ...page, latest_merged: { ...restored, restore_comparison: { status: "CURRENT_UNAVAILABLE" } } }));
    expect(screen.getByText("This point lacks the verified restore details required for comparison.")).toBeVisible();
  });
});

it("rejects unknown operation statuses in release updates", () => {
  const operation = {
    id: "v4", handler: "external-contextual-backfill@1", classification: "APPROVAL_REQUIRED",
    purpose: "V4 backfill", environment: "operating", database: "football",
    source_pr: 369, merge_sha: next, depends_on: [], status: "SUCCESS",
  };
  expect(() => parseReleaseView({ ...view(), active_operations: [operation] })).toThrow("Invalid release operations");
});

it("shows activated operations awaiting the worker and the worker's lifecycle", () => {
  const operation = {
    id: "result-review-cases", handler: "verify-migration-ledger@1", classification: "MANUAL",
    purpose: "Register disputed-result cases", environment: "operating", database: "football",
    source_pr: 395, merge_sha: next, depends_on: [], status: "AWAITING_WORKER",
    reason: "Activated, but no operation worker has checked it recently.",
  };
  const worker = { checked_at: "2026-11-17T10:00:00Z", worker: "BACKING_OFF", worker_pid: null, started_at: null,
    last_exit_at: "2026-11-17T09:59:00Z", last_exit_status: 3, consecutive_failures: 2,
    next_start_at: "2026-11-17T10:04:00Z", reason: "The last run exited with status 3; retrying after a backoff.", stale: false };
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parseReleaseView({ ...view(), active_operations: [operation], operation_worker: worker })} createSource={() => source} />);
  expect(screen.getByText(/Register disputed-result cases · Awaiting the operation worker/)).toBeVisible();
  expect(screen.getByText(/Operation worker: backing off after a failure, checked .* with status 3\. Next run/)).toBeVisible();
  expect(() => parseReleaseView({ ...view(), active_operations: [operation], operation_worker: { ...worker, worker: "HUNG" } })).toThrow("Invalid operation worker status");
});

it("shows a command operation's job, ledger stages, before/after gaps and issue evidence", () => {
  const operation = {
    id: "historical-recovery-486", handler: "historical-recovery@1", classification: "AUTOMATIC",
    purpose: "Finish the comprehensive historical recovery", environment: "operating", database: "football",
    source_pr: 488, merge_sha: next, depends_on: [], status: "WAITING_FOR_EXECUTOR", issues: [486, 471],
    ledger_kind: "COMPREHENSIVE_HISTORY_471", launches: 0,
    executor: { backend_pid: 746601, application: "", since: "2026-11-22T16:51:49Z" },
    stages: { PLAN: { status: "COMPLETED" }, RESULT_RECOVERY: { status: "RUNNING" } },
    measurements: { overdue_unresolved: { before: 40, after: null } },
    issue_reports: { "486": { report: "COMPLETED-abc", url: "https://github.com/o/r/issues/486#c1" } },
  };
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parseReleaseView({ ...view(), active_operations: [operation] })} createSource={() => source} />);
  expect(screen.getByText(/Finish the comprehensive historical recovery · Following another executor/)).toBeVisible();
  expect(screen.getByText("1 of 2 stages done · result recovery running")).toBeVisible();
  expect(screen.getByText("PLAN").closest("li")).toHaveTextContent("PLAN · done");
  expect(screen.getByText("RESULT_RECOVERY").closest("li")).toHaveTextContent("RESULT_RECOVERY · running");
  expect(screen.getByText(/Database backend 746601/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "#486" })).toHaveAttribute("href", "https://github.com/o/r/issues/486#c1");
  expect(screen.getByText(/#471 \(not posted yet\)/)).toBeInTheDocument();
  expect(() => parseReleaseView({ ...view(), active_operations: [{ ...operation, measurements: { x: { before: "1", after: 2 } } }] }))
    .toThrow("Invalid release operations");
});

it("shows the duplicate sweep's own counts and rejects a malformed report", () => {
  const summary = {
    started_at: "2026-12-13T05:00:00Z", completed_at: null, next_sweep_at: "2026-12-14T05:00:00Z",
    days: { discovered: 726, scheduled: 740, done: 300, left: 440, failed: 2 },
    pairs: { resolved: 12, dismissed: 3, awaiting_evidence: 760, owner_decision: 69, failed: 4,
      permission_refused: 1, unconfirmed: 1, recurring: 700, recreated: 0 },
    reasons: { OCCURRENCE_UNPROVEN: 506 }, permission_refusals: { fotmob: 1 }, failure_classes: { PERMISSION_REFUSED: 1 },
  };
  const operation = {
    id: "duplicate-history-sweep", handler: "duplicate-history-sweep@1", classification: "AUTOMATIC",
    purpose: "Run the daily Resolve Duplicates history sweep", environment: "operating", database: "football",
    source_pr: 1199, merge_sha: next, depends_on: [], status: "RUNNING", duplicate_sweep: { summary },
  };
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parseReleaseView({ ...view(), active_operations: [operation] })} createSource={() => source} />);
  expect(screen.getByText("300 of 740 swept (726 discovered, 440 left) · 2 failed")).toBeInTheDocument();
  expect(screen.getByText("12 resolved · 3 dismissed as two matches")).toBeInTheDocument();
  expect(screen.getByText(/760 awaiting evidence · 69 need your decision · 4 failed\s+\(1 refused by provider permission, 1 unconfirmed\)/)).toBeInTheDocument();
  expect(screen.getByText("700 held since an earlier sweep · 0 recreated after a reversed decision")).toBeInTheDocument();
  expect(screen.getByText("fotmob").closest("li")).toHaveTextContent("fotmob: 1");
  expect(() => parseReleaseView({ ...view(), active_operations: [{ ...operation,
    duplicate_sweep: { summary: { ...summary, pairs: { ...summary.pairs, failed: -1 } } } }] }))
    .toThrow("Invalid release operations");
});

const pausable = {
  id: "team-identity", handler: "team-identity-reconciliation@1", classification: "AUTOMATIC",
  purpose: "Merge duplicate teams", environment: "operating", database: "football",
  source_pr: 600, merge_sha: next, depends_on: [], status: "PENDING", pause_action: "PAUSE",
};

it("pauses a pending operation, shows the unapplied request and resumes it", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json({ operation_id: "team-identity", paused: true, status: "PENDING", pause_request: "PAUSE_REQUESTED" }))
    .mockResolvedValueOnce(Response.json({ error: "Could not save the pause choice. Try again." }, { status: 500 }))
    .mockResolvedValueOnce(Response.json({ operation_id: "team-identity", paused: false, status: "PAUSED", pause_request: "RESUME_REQUESTED" }));
  vi.stubGlobal("fetch", request);
  const { source, emit } = fakeSource();
  const initial = { ...view(), active_operations: [pausable] };
  render(<ReleaseAdmin initial={parseReleaseView(initial)} createSource={() => source} />);
  fireEvent.click(screen.getByRole("button", { name: "Pause operation team-identity" }));
  expect(await screen.findByText("The worker pauses it after its current step.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Pause requested operation team-identity" })).toBeDisabled();
  expect(request).toHaveBeenLastCalledWith("/admin/api/releases/operations/pause",
    expect.objectContaining({ body: '{"operation_id":"team-identity","paused":true}' }));

  act(() => emit({ ...initial, active_operations: [{ ...pausable, pause_action: "RESUME", pause_request: "PAUSE_REQUESTED" }] }));
  expect(screen.getByText(/Merge duplicate teams · Pending \(pausing\)/)).toBeVisible();
  expect(screen.getByText(/Pause requested; the operation worker applies it after its current step/)).toBeVisible();

  const paused = { ...pausable, status: "PAUSED", pause_action: "RESUME", paused_status: "RUNNING", paused_at: "2026-11-17T10:05:00Z",
    job_stopping: true, reason: "Paused from Admin. Other operations run first; resume to continue from the saved checkpoint." };
  act(() => emit({ ...initial, active_operations: [paused] }));
  expect(screen.getByText(/Paused .*; resumes as running · the stopped job is still exiting/)).toBeVisible();
  expect(screen.getByText(/Other operations run first\. Resume it to continue/)).toBeVisible();
  const resume = screen.getByRole("button", { name: "Resume operation team-identity" });
  fireEvent.click(resume);
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not save the pause choice");
  expect(resume).toBeEnabled();
  fireEvent.click(resume);
  expect(await screen.findByRole("button", { name: "Resume requested operation team-identity" })).toBeDisabled();
});

it("leads a failed operation with a plain problem, its stage, progress and the next step", () => {
  const failed = {
    ...pausable, status: "FAILED", retry_token: "a".repeat(32), retry_attempts: 3, max_attempts: 3,
    processed: 750, remaining: 250, reason: "QueryCanceled (57014)", updated_at: "2026-11-17T10:06:00Z",
    cutover_yields: { count: 4, max_seconds: 131.4, breaches: 1 },
    failure: { at: "2026-11-17T10:06:00Z", summary: "A database statement ran past its time limit, usually because the host was busy.",
      error: "QueryCanceled (57014)", stage: "SETTLE" },
  };
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parseReleaseView({ ...view(), active_operations: [failed] })} createSource={() => source} />);
  expect(screen.getByText("750 processed · 250 remaining (75%) · attempt 3 of 3 failed · gave way to releases 4× (longest 131 s) · 1 late")).toBeVisible();
  expect(screen.getByText(/A database statement ran past its time limit/)).toBeVisible();
  expect(screen.getByText(/· stage SETTLE/)).toBeVisible();
  expect(screen.getByText(/Review the problem, then select Retry/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Retry operation team-identity" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Pause operation team-identity" })).toBeVisible();
  expect(() => parseReleaseView({ ...view(), active_operations: [{ ...failed, failure: { at: "t" } }] })).toThrow("Invalid release operations");
  expect(() => parseReleaseView({ ...view(), active_operations: [{ ...failed, pause_action: "STOP" }] })).toThrow("Invalid release operations");
});

it("offers no pause control for finished operations or release history", () => {
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parseReleaseView({ ...view(), active_operations: [{ ...pausable, status: "CANCELLED", pause_action: undefined, reason: "Owner decision" }] })} createSource={() => source} />);
  expect(screen.queryByRole("button", { name: /Pause operation/ })).toBeNull();
  expect(screen.getByText("Decision")).toBeInTheDocument();
});

it("displays mother PR exemption decisions, skipped/deferred operations and genuine blockers", () => {
  const motherRelease = {
    ...blocked,
    state: "BLOCKED",
    mother_pr_exemption: {
      applied: false,
      pr_number: 1019,
      task_issue: 1018,
      detection_signals: ["programme_registration", "mother_pr_label"],
      manifests_inspected: 10,
      ignored_none_manifests: 9,
      skipped_operations: [{ id: "old-op", handler: "verify-migration-ledger@1", reason: "ALREADY_COMPLETED", detail: "Preserved COMPLETED operation.", manifest: "infrastructure/release/operations/old.json" }],
      deferred_operations: [{ id: "soccerway-remediation-drain-1018", handler: "result-recovery-drain@1", classification: "AUTOMATIC", purpose: "Drain recovery", manifest: "infrastructure/release/operations/drain.json" }],
      blockers: [{ code: "MALFORMED_DECLARATION", detail: "bad.json: invalid JSON", manifest: "infrastructure/release/operations/bad.json" }],
    },
  };
  const parsed = parseReleaseView({ ...view(), latest_merged: motherRelease, releases: [motherRelease] });
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parsed} createSource={() => source} />);
  expect(screen.getAllByText(/Mother PR deployment blocked by safeguard/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/10 declaration\(s\) inspected · 9 NONE ignored · 1 skipped · 1 deferred/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/MALFORMED_DECLARATION/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/soccerway-remediation-drain-1018/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/old-op/).length).toBeGreaterThan(0);
  expect(() => parseReleaseView({
    ...view(),
    releases: [{ ...blocked, mother_pr_exemption: { applied: true, manifests_inspected: -1, ignored_none_manifests: 0 } }],
  })).toThrow("Invalid mother PR exemption");
});

it("displays change-aware scope, backup decision, performance breakdown and comparison", () => {
  const accelerated = {
    ...blocked,
    state: "SUCCEEDED",
    step: "VERIFY",
    blocked_reason: null,
    duration_seconds: 120,
    restarted_services: ["api"],
    kept_services: ["web"],
    deployment_impact: {
      docs_only: false,
      affected_components: ["python_code"],
      unaffected_components: ["go", "web"],
      reusable_artifacts: ["go_bins", "web_build"],
      services_to_restart: ["api"],
      fallback_full_build: false,
    },
    backup_decision: {
      risk_level: "LOW",
      backup_requirement: "ROUTINE_PROTECTION",
      method: "ROUTINE_PROTECTION_VERIFIED",
      reason: "Routine 24h recovery protection is fresh.",
      reused_snapshot_id: "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
      escalated: false,
    },
    performance_summary: {
      queue_wait_seconds: 25,
      active_execution_seconds: 95,
      backup_wait_seconds: 0,
      slowest_stage: "PREPARE",
      slowest_stage_seconds: 70,
      recovered_stages: ["DEPLOY"],
      bottlenecks: [],
    },
    lock_contention: {
      lock_name: "release-backups",
      holder_pid: 9999,
      holder_alive: true,
      waited_seconds: 12,
    },
  };
  const parsed = parseReleaseView({
    ...view(),
    latest_merged: accelerated,
    releases: [accelerated],
    performance_comparison: {
      baseline_average_seconds: 1200,
      recent_average_seconds: 120,
      duration_improvement_percent: 90,
      baseline_backup_wait_avg_seconds: 1800,
      recent_backup_wait_avg_seconds: 0,
      backup_wait_reduction_percent: 100,
      baseline_sample_count: 5,
      recent_sample_count: 2,
    },
  });
  const { source } = fakeSource();
  render(<ReleaseAdmin initial={parsed} createSource={() => source} />);
  expect(screen.getByText(/Change-aware scope/)).toBeInTheDocument();
  expect(screen.getByText(/Risk LOW/)).toBeInTheDocument();
  expect(screen.getByText(/Reused verified routine 24h recovery point/)).toBeInTheDocument();
  expect(screen.getByText(/Deployment performance breakdown/)).toBeInTheDocument();
  expect(screen.getByText(/90% faster/)).toBeInTheDocument();
  expect(screen.getByText(/100% reduction/)).toBeInTheDocument();
});

it("renders an exempt icon button only on exemptable blocked deployments and submits owner exemption", async () => {
  const token = "f".repeat(32);
  const exemptable = {
    ...blocked,
    step: "DEPLOY",
    blocked_reason: `Invalid operation declaration for ${next.slice(0, 12)}: Each PR must add one uniquely named operation declaration JSON file.`,
    pull_request: { number: 1072, url: "https://github.com/example/repo/pull/1072" },
    exemption_action: {
      token,
      code: "MISSING_OPERATION_DECLARATION" as const,
      merge_sha: next,
      pull_request: 1072,
      detail: `Invalid operation declaration for ${next.slice(0, 12)}: Each PR must add one uniquely named operation declaration JSON file.`,
    },
  };
  const request = vi.fn(async () => new Response(JSON.stringify({ sha: next, pull_request: 1072, code: "MISSING_OPERATION_DECLARATION" }), { status: 202 }));
  vi.stubGlobal("fetch", request);
  vi.stubGlobal("confirm", vi.fn(() => true));

  const expiry = new Date(Date.now() + 60_000).toISOString();

  // Non-exemptable blocked deployment renders no exempt icon button.
  const { unmount } = render(
    <OwnerSessionProvider initialExpiry={expiry}>
      <ReleaseAdmin initial={parseReleaseView({ ...view(), latest_merged: blocked, releases: [blocked] })} createSource={() => fakeSource().source} />
    </OwnerSessionProvider>,
  );
  expect(screen.queryByRole("button", { name: /Exempt blocked PR/ })).toBeNull();
  unmount();

  render(
    <OwnerSessionProvider initialExpiry={expiry}>
      <ReleaseAdmin initial={parseReleaseView({ ...view(), latest_merged: exemptable, releases: [exemptable] })} createSource={() => fakeSource().source} />
    </OwnerSessionProvider>,
  );
  const iconButtons = screen.getAllByRole("button", { name: "Exempt blocked PR #1072" });
  expect(iconButtons.length).toBeGreaterThan(0);
  fireEvent.click(iconButtons[0]);

  expect(screen.getByText("Missing operation declaration")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Exempt deployment" }));

  await waitFor(() => expect(request).toHaveBeenCalledWith("/admin/api/releases/exemptions", expect.objectContaining({
    method: "POST",
    body: expect.stringContaining(`"token":"${token}"`),
  })));
  expect(await screen.findByText(/Exemption recorded for PR #1072/)).toBeVisible();
});

it("displays applied owner operation-declaration exemptions in release details", () => {
  const succeeded = {
    ...blocked,
    state: "SUCCEEDED",
    step: "VERIFY",
    blocked_reason: null,
    outcome: "Deployed.",
    undeclared_exemptions: [{
      sha: next,
      pull_request: 1072,
      code: "MISSING_OPERATION_DECLARATION",
      reason: "Frontend-only cleanup; no operation required.",
      exempted_by: "admin-owner",
      exempted_at: "2026-12-10T10:00:00Z",
    }],
  };
  render(<ReleaseAdmin initial={parseReleaseView({ ...view(), latest_merged: succeeded, releases: [succeeded] })} createSource={() => fakeSource().source} />);
  expect(screen.getByText("Owner operation-declaration exemptions applied (1)")).toBeVisible();
  expect(screen.getByText(/Frontend-only cleanup; no operation required\./)).toBeVisible();
});

describe("Running version unblock icon button", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is disabled when no unblock action is available and resumes deployments when paused", async () => {
    const succeeded = { ...blocked, state: "SUCCEEDED", step: "VERIFY", blocked_reason: null };
    const cleanView = parseReleaseView({
      ...view(),
      latest_merged: succeeded,
      releases: [succeeded],
      deployment_pause: { paused: false },
    });
    const { unmount } = render(<ReleaseAdmin initial={cleanView} createSource={() => fakeSource().source} />);
    const runningBox = screen.getByRole("region", { name: "Running version" });
    const disabledBtn = within(runningBox).getByRole("button", { name: "No blocked release agent actions" });
    expect(disabledBtn).toBeDisabled();
    unmount();

    const pausedView: ReleaseView = { ...cleanView, deployment_pause: { paused: true, paused_at: "2026-11-17T10:10:00Z" } };
    const request = vi.fn(async () => Response.json({ paused: false }));
    vi.stubGlobal("fetch", request);
    render(<ReleaseAdmin initial={pausedView} createSource={() => fakeSource().source} />);
    const pausedRunningBox = screen.getByRole("region", { name: "Running version" });

    const resumeBtn = within(pausedRunningBox).getByRole("button", { name: "Unblock release agent: resume deployments" });
    expect(resumeBtn).toBeEnabled();
    fireEvent.click(resumeBtn);
    await waitFor(() => expect(request).toHaveBeenCalledWith(
      "/admin/api/releases/deployment-pause",
      expect.objectContaining({ method: "POST", body: '{"paused":false}' }),
    ));
    expect(await within(pausedRunningBox).findByText("Deployments resumed.")).toBeVisible();
  });

  it("queues a release retry when a retry token is available", async () => {
    const token = "d".repeat(32);
    const failed = { ...blocked, state: "FAILED", step: "PREPARE", blocked_reason: null, outcome: "Timed out.", retry_action: { token } };
    const retryView = parseReleaseView({ ...view(), latest_merged: failed, releases: [failed] });
    const request = vi.fn(async () => new Response(null, { status: 202 }));
    vi.stubGlobal("fetch", request);

    render(<ReleaseAdmin initial={retryView} createSource={() => fakeSource().source} />);
    const runningBox = screen.getByRole("region", { name: "Running version" });
    const retryBtn = within(runningBox).getByRole("button", { name: /Unblock release agent: retry release/ });
    fireEvent.click(retryBtn);

    await waitFor(() => expect(request).toHaveBeenCalledWith(
      "/admin/api/releases/retry",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ release_id: failed.release_id, sha: failed.sha, request_id: token }),
      }),
    ));
    expect(await within(runningBox).findByText(/Retry queued for/)).toBeVisible();
  });

  it("resumes paused operations when no deployment pause or release retry is active", async () => {
    const succeeded = { ...blocked, state: "SUCCEEDED", step: "VERIFY", blocked_reason: null };
    const opView = parseReleaseView({
      ...view(),
      latest_merged: succeeded,
      releases: [succeeded],
      active_operations: [{
        id: "op-1",
        handler: "verify-migration-ledger@1",
        classification: "MANUAL",
        purpose: "Op 1",
        environment: "operating",
        database: "football",
        source_pr: 395,
        merge_sha: next,
        depends_on: [],
        status: "PAUSED",
        pause_action: "RESUME",
      }],
    });
    const request = vi.fn(async () => Response.json({ operation_id: "op-1", paused: false, status: "PAUSED" }));
    vi.stubGlobal("fetch", request);

    render(<ReleaseAdmin initial={opView} createSource={() => fakeSource().source} />);
    const runningBox = screen.getByRole("region", { name: "Running version" });
    const opBtn = within(runningBox).getByRole("button", { name: "Unblock release agent: resume or retry operations" });
    fireEvent.click(opBtn);

    await waitFor(() => expect(request).toHaveBeenCalledWith(
      "/admin/api/releases/operations/pause",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ operation_id: "op-1", paused: false }) }),
    ));
    expect(await within(runningBox).findByText("Requested operation resume and retry.")).toBeVisible();
  });

  it("renders PERMANENT (red) and TEMPORARY (green) badges, progress bar, and resource waiting details", () => {
    const opView = parseReleaseView({
      ...view(),
      active_operations: [
        {
          id: "perm-sweep",
          handler: "duplicate-history-sweep@1",
          classification: "AUTOMATIC",
          lifecycle: "PERMANENT",
          purpose: "Sweep duplicate matchdays",
          environment: "operating",
          database: "football",
          source_pr: 1197,
          merge_sha: next,
          depends_on: [],
          status: "RUNNING",
          progress: {
            current_stage: "sweep_duplicate_days",
            current_activity: "Sweeping 10 of 20 candidate days.",
            completed_units: 10,
            total_units: 20,
            remaining_units: 10,
            progress_percent: 50,
            successful_units: 10,
            failed_units: 0,
            skipped_units: 0,
            cycle_number: 3,
          },
        },
        {
          id: "temp-standings",
          handler: "recover-standings@1",
          classification: "AUTOMATIC",
          lifecycle: "TEMPORARY",
          purpose: "Recover standings",
          environment: "operating",
          database: "football",
          source_pr: 1551,
          merge_sha: next,
          depends_on: [],
          status: "WAITING_FOR_RESOURCES",
          scheduling: {
            blocking_operations: ["perm-sweep"],
            conflicting_resources: ["fixtures"],
            waiting_since: "2026-12-18T14:00:00Z",
          },
          progress: {
            current_stage: "recover_cross_provider_standings",
            current_activity: "Waiting for perm-sweep on fixtures.",
            completed_units: 0,
            total_units: 45,
            remaining_units: 45,
            progress_percent: 0,
            successful_units: 0,
            failed_units: 0,
            skipped_units: 0,
          },
        },
        {
          id: "perm-idle",
          handler: "team-identity-reconciliation@1",
          classification: "AUTOMATIC",
          lifecycle: "PERMANENT",
          purpose: "Reconcile team identities",
          environment: "operating",
          database: "football",
          source_pr: 1110,
          merge_sha: next,
          depends_on: [],
          status: "WAITING_FOR_PREREQUISITES",
          progress: {
            completed_units: 5, successful_units: 5, failed_units: 0, skipped_units: 0,
            last_completed_cycle_at: "2026-12-19T01:00:00Z", next_scheduled_at: "2026-12-19T07:00:00Z",
          },
        },
        {
          id: "legacy-unknown",
          handler: "retired-handler@9",
          classification: "AUTOMATIC",
          lifecycle: "UNCLASSIFIED",
          purpose: "Retired handler",
          environment: "operating",
          database: "football",
          source_pr: 900,
          merge_sha: next,
          depends_on: [],
          status: "BLOCKED",
        },
      ],
    });

    render(<ReleaseAdmin initial={opView} createSource={() => fakeSource().source} />);
    const permBadge = screen.getAllByText("PERMANENT")[0];
    expect(permBadge).toBeVisible();
    expect(permBadge.className).toContain("red");

    const tempBadge = screen.getAllByText("TEMPORARY")[0];
    expect(tempBadge).toBeVisible();
    expect(tempBadge.className).toContain("emerald");

    expect(screen.getByRole("progressbar", { name: "perm-sweep progress" })).toHaveAttribute("aria-valuenow", "50");
    expect(screen.getByText(/Waiting for perm-sweep \(fixtures\)/)).toBeVisible();
    expect(screen.getAllByText("UNCLASSIFIED")[0].className).toContain("amber");
    // A permanent operation between cycles reads as healthy, not as blocked or unfinished.
    expect(screen.getByText("Reconcile team identities · Healthy, next cycle scheduled")).toBeVisible();

    const list = screen.getByRole("region", { name: "Post-deployment operations" });
    fireEvent.click(within(list).getByRole("button", { name: "Permanent (2)" }));
    expect(within(list).queryByText(/Recover standings ·/)).toBeNull();
    expect(within(list).getByText(/Sweep duplicate matchdays ·/)).toBeVisible();
    fireEvent.click(within(list).getByRole("button", { name: "Temporary (1)" }));
    expect(within(list).getByText(/Recover standings ·/)).toBeVisible();
    expect(within(list).queryByText(/Sweep duplicate matchdays ·/)).toBeNull();
  });
});
