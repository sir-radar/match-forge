import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { committedChange, FakeEventSource } from "@/test-utils/fake-event-source";
vi.stubGlobal("EventSource", FakeEventSource);
const { api, ApiError } = await import("@/lib/api");
const { parseSyncRun, parseSyncRuns } = await import("@/lib/contracts");
const { mergeSyncRuns, useSyncAdminState } = await import("@/hooks/use-sync-admin");

const active = parseSyncRun({ run_id: "active", sync_type: "MVP_SYNC", status: "RUNNING", requested_at: "2026-10-13T10:00:00Z", started_at: "2026-10-13T10:00:01Z", finished_at: null, requested_date: "2026-10-13", parameters: {}, summary: {}, error_message: null, log_path: null });
const completed = { ...active, status: "CANCELLED" as const, finished_at: "2026-10-13T10:01:00Z" };
const response = parseSyncRuns({ checkpoint: "v1;admin:sync=1", runs: [active], coverage: {
  eligible_history: 0, excluded_history: 0, provisional_fixtures: 0, verified_provider_matches: 0, identity_conflicts: 0,
  historical_matches: 0, competitions_with_history: 0, teams_with_10_matches: 0, teams_below_10_matches: 0, scheduled_fixtures: 0, forecast_available: 0, not_enough_history: 0, mapping_failures: 0, source_conflicts: 0, missing_live_scores: 0, fotmob_mapped: 0, fotmob_unmapped: 0, pitchapi_mapped: 0, pitchapi_unmapped: 0, fotmob_history: 0, pitchapi_history: 0, api_football_requests_used: 0, api_football_remaining: -1, api_football_exhausted: false,
} });
function eligibility(assignments: Record<string, string[]>, claims: NonNullable<typeof response.eligibility>["claims"] = [], queues: string[] = []) {
  return { claims, operations: Object.fromEntries(Object.entries(assignments).map(([type, lanes]) => {
    const conflicts = claims.filter((claim) => lanes.includes(claim.lane));
    return [type, { lanes, conflicts, eligible: !conflicts.length || queues.includes(type), queues: queues.includes(type), reason: conflicts.length ? "The server reports a lane conflict." : undefined }];
  })) };
}
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }

const settle = async (ms = 1) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const runChange = (offset: number, runId: string, status: string) => committedChange("admin:sync", offset, { entity_type: "sync_run", entity_id: runId, changes: ["run_status"], invalidates: ["sync_run"], payload: { status, sync_type: "MVP_SYNC" } });

describe("admin sync status", () => {
  // The tab's manager is shared: unmount and let its pending reconnect run.
  afterEach(async () => { cleanup(); if (vi.isFakeTimers()) await vi.runOnlyPendingTimersAsync(); vi.restoreAllMocks(); vi.useRealTimers(); });
  it("discovers scheduled work from committed changes without polling", async () => {
    vi.useFakeTimers();
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, runs: [] });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await settle(); await settle();
    expect(state.result.current.active).toHaveLength(0);
    expect(decodeURIComponent(FakeEventSource.latest().url)).toBe("/api/events?scopes=admin:sync&checkpoint=v1;admin:sync=1");
    const stream = FakeEventSource.latest();
    stream.emit("ready", { checkpoint: "v1;admin:sync=1" });
    for (let heartbeat = 0; heartbeat < 30; heartbeat++) {
      await settle(20_000);
      stream.emit("heartbeat", { at: new Date().toISOString(), checkpoint: "v1;admin:sync=1" });
    }
    expect(status).toHaveBeenCalledTimes(1);
    status.mockResolvedValue(response);
    FakeEventSource.latest().emit("change", runChange(2, "active", "RUNNING"));
    await settle(600);
    expect(state.result.current.active).toHaveLength(1);
    expect(status).toHaveBeenCalledTimes(2);
  });
  it("preserves running and terminal status against delayed snapshots", () => {
    expect(mergeSyncRuns([active], [{ ...active, status: "QUEUED" }])[0]).toEqual(active);
    for (const status of ["SUCCEEDED", "FAILED", "CANCELLED"] as const) {
      const terminal = { ...completed, status };
      expect(mergeSyncRuns([terminal], [active])[0]).toEqual(terminal);
      expect(mergeSyncRuns([terminal], [{ ...active, status: "QUEUED" }])[0]).toEqual(terminal);
    }
  });
  it("reloads only the changed run and cannot regress a stopped run", async () => {
    vi.useFakeTimers();
    const delayed = deferred<typeof active>();
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue(response);
    const run = vi.spyOn(api, "syncRun").mockReturnValue(delayed.promise);
    vi.spyOn(api, "stopSyncRun").mockResolvedValue(completed);
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await settle(); await settle();
    expect(state.result.current.active).toHaveLength(1);
    FakeEventSource.latest().emit("change", { ...runChange(2, "active", "RUNNING"), changes: ["progress"] });
    FakeEventSource.latest().emit("change", { ...runChange(3, "active", "RUNNING"), changes: ["progress"] });
    await settle(1100);
    expect(run).toHaveBeenCalledTimes(1);
    expect(status).toHaveBeenCalledTimes(1);
    await act(async () => { await state.result.current.stop(active); });
    expect(state.result.current.active).toHaveLength(0);
    await act(async () => delayed.resolve(active));
    expect(state.result.current.runs[0].status).toBe("CANCELLED");
    const count = status.mock.calls.length;
    await settle(10 * 60_000);
    expect(status).toHaveBeenCalledTimes(count);
  });
  it("keeps independent lanes usable and blocks duplicate pending submissions", async () => {
    const posted = deferred<typeof active>();
    vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, eligibility: eligibility({
      MVP_SYNC: ["TEST_BULK"], FOTMOB_SYNC: ["TEST_FOTMOB"], PITCHAPI_SYNC: ["TEST_PITCHAPI"],
    }, [{ lane: "TEST_BULK", run_id: "active", sync_type: "MVP_SYNC", status: "RUNNING" }]) });
    vi.spyOn(api, "syncRun").mockResolvedValue({ ...active, run_id: "fotmob", sync_type: "FOTMOB_SYNC" });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await Promise.resolve(); });
    expect(state.result.current.laneBusy("MVP_SYNC")).toBe(true);
    expect(state.result.current.laneBusy("FOTMOB_SYNC")).toBe(false);
    const submit = vi.fn(() => posted.promise);
    let mutation!: Promise<void>;
    act(() => { mutation = state.result.current.start("FOTMOB_SYNC", submit); void state.result.current.start("FOTMOB_SYNC", submit); });
    expect(submit).toHaveBeenCalledTimes(1);
    expect(state.result.current.laneBusy("FOTMOB_SYNC")).toBe(true);
    expect(state.result.current.laneBusy("PITCHAPI_SYNC")).toBe(false);
    await act(async () => { posted.resolve({ ...active, run_id: "fotmob", sync_type: "FOTMOB_SYNC" }); await mutation; });
    expect(state.result.current.active).toHaveLength(2);
    state.unmount();
  });
  it("scopes external controls to the selected source while bulk and another source are active", async () => {
    const bulk = { ...active, run_id: "bulk", sync_type: "EXTERNAL_PREDICTIONS" as const };
    const source = { ...bulk, run_id: "source-a", parameters: { source: "a" }, lanes: ["TEST_SOURCE_A"] };
    const failed = { ...bulk, run_id: "source-b", status: "FAILED" as const, parameters: { source: "b" }, lanes: ["TEST_SOURCE_B"] };
    const retried = { ...failed, run_id: "source-b-retry", status: "QUEUED" as const };
    vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, runs: [source, bulk, failed], eligibility: eligibility({ EXTERNAL_PREDICTIONS: ["TEST_EXTERNAL"] }, [
      { lane: "TEST_EXTERNAL", run_id: "bulk", sync_type: bulk.sync_type, status: "RUNNING" },
      { lane: "TEST_SOURCE_A", run_id: "source-a", sync_type: source.sync_type, status: "RUNNING" },
    ]) });
    const retry = vi.spyOn(api, "retrySyncRun").mockResolvedValue(retried);
    const stop = vi.spyOn(api, "stopSyncRun").mockResolvedValue({ ...source, status: "CANCELLED" });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await Promise.resolve(); });
    expect(state.result.current.laneBusy("EXTERNAL_PREDICTIONS")).toBe(true);
    expect(state.result.current.retryBlocked(source)).toBe(true);
    expect(state.result.current.retryBlocked(failed)).toBe(false);
    await act(async () => { await state.result.current.retry(failed); });
    expect(retry).toHaveBeenCalledExactlyOnceWith("source-b");
    await act(async () => { await state.result.current.stop(source); });
    expect(stop).toHaveBeenCalledExactlyOnceWith("source-a");
    expect(state.result.current.active).toEqual(expect.arrayContaining([bulk, retried]));
  });
  it("lets bulk collection and settlement start alongside a source job", async () => {
    const source = { ...active, sync_type: "EXTERNAL_PREDICTIONS" as const, parameters: { source: "a" } };
    const state = renderHook(() => useSyncAdminState("2026-10-13", { ...response, runs: [source] }));
    expect(state.result.current.laneBusy("EXTERNAL_PREDICTIONS")).toBe(false);
    expect(state.result.current.laneBusy("EXTERNAL_PREDICTION_SETTLEMENT")).toBe(false);
  });
  it("keeps lane failures separate and reloads authoritative status after a conflict", async () => {
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, runs: [] });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await Promise.resolve(); });
    const fail = vi.fn(async () => { throw new ApiError("provider unavailable", 503); });
    await act(async () => { await state.result.current.start("FOTMOB_SYNC", fail); });
    expect(state.result.current.actionErrors.FOTMOB_SYNC).toContain("provider unavailable");
    expect(state.result.current.actionErrors.PITCHAPI_SYNC).toBeUndefined();
    expect(state.result.current.laneBusy("FOTMOB_SYNC")).toBe(false);
    const conflict = vi.fn(async () => { throw new ApiError("lane is occupied", 409); });
    const before = status.mock.calls.length;
    status.mockResolvedValue(response);
    await act(async () => { await state.result.current.start("MVP_SYNC", conflict); });
    expect(status).toHaveBeenCalledTimes(before + 1);
    expect(state.result.current.active).toEqual([active]);
    expect(state.result.current.actionErrors.MVP_SYNC).toBe("lane is occupied");
    expect(state.result.current.actionErrors.FOTMOB_SYNC).toContain("provider unavailable");
    state.unmount();
  });
  it("clears a lane error on retry and ignores a mutation finishing after unmount", async () => {
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, runs: [] });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await state.result.current.start("FOTMOB_SYNC", async () => { throw new Error("offline"); }); });
    expect(state.result.current.actionErrors.FOTMOB_SYNC).toContain("offline");
    const posted = deferred<typeof active>();
    let mutation!: Promise<void>;
    act(() => { mutation = state.result.current.start("FOTMOB_SYNC", () => posted.promise); });
    expect(state.result.current.actionErrors.FOTMOB_SYNC).toBeUndefined();
    const before = status.mock.calls.length;
    state.unmount();
    await act(async () => { posted.resolve({ ...active, sync_type: "FOTMOB_SYNC" }); await mutation; });
    expect(status).toHaveBeenCalledTimes(before);
  });
  it("blocks only syncs that share data with an active run", async () => {
    const history = { ...active, run_id: "history", sync_type: "HISTORY_BACKFILL" as const };
    const assignments = { MVP_SYNC: ["TEST_HISTORY", "TEST_MODELS"], ALL_DATA: ["TEST_HISTORY", "TEST_MODELS"], HISTORY_BACKFILL: ["TEST_HISTORY"], FORECAST_REFRESH: ["TEST_MODELS"] };
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, runs: [history], eligibility: eligibility(assignments, [
      { lane: "TEST_HISTORY", run_id: "history", sync_type: "HISTORY_BACKFILL", status: "RUNNING" },
    ]) });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await Promise.resolve(); });
    expect(state.result.current.laneBusy("MVP_SYNC")).toBe(true);
    expect(state.result.current.laneBusy("ALL_DATA")).toBe(true);
    for (const type of ["RESULT_RECOVERY", "FORECAST_REFRESH", "EXTERNAL_PREDICTION_SETTLEMENT", "FOTMOB_SYNC"] as const) {
      expect(state.result.current.laneBusy(type)).toBe(false);
    }
    status.mockResolvedValue({ ...response, runs: [{ ...active, run_id: "forecast", sync_type: "FORECAST_REFRESH" }], eligibility: eligibility(assignments, [
      { lane: "TEST_MODELS", run_id: "forecast", sync_type: "FORECAST_REFRESH", status: "RUNNING" },
    ]) });
    vi.spyOn(api, "syncRun").mockResolvedValue({ ...history, status: "SUCCEEDED", finished_at: "2026-10-13T10:05:00Z" });
    await act(async () => { await state.result.current.reload(); });
    expect(state.result.current.laneBusy("MVP_SYNC")).toBe(true);
    expect(state.result.current.laneBusy("HISTORY_BACKFILL")).toBe(false);
    expect(parseSyncRun({ ...active, sync_type: "RIVALRY_MAINTENANCE" }).sync_type).toBe("RIVALRY_MAINTENANCE");
    state.unmount();
  });
  it("submits independent work and queues Soccerway during continuous backfill", async () => {
    vi.useFakeTimers();
    const background = { ...active, run_id: "background", sync_type: "SOCCERWAY_BACKFILL" as const };
    const queued = { ...background, run_id: "manual", status: "QUEUED" as const, queue_position: 1 };
    const started = { ...queued, status: "RUNNING" as const, queue_position: undefined };
    const claim = { lane: "SOCCERWAY_BACKFILL", run_id: "background", sync_type: "SOCCERWAY_BACKFILL", status: "RUNNING" };
    const snapshot = { ...response, runs: [background], eligibility: eligibility({
      SOCCERWAY_BACKFILL: ["SOCCERWAY_BACKFILL"], SOCCERWAY_LIVE: ["LIVE_SOCCERWAY"],
      FOTMOB_SYNC: ["LIVE_FOTMOB"], PITCHAPI_SYNC: ["LIVE_PITCHAPI"], RESULT_RECOVERY: ["RESULT_RECOVERY"],
      FORECAST_REFRESH: ["FORECASTS"], EXTERNAL_PREDICTIONS: ["EXTERNAL_PREDICTIONS"], EXTERNAL_PREDICTION_SETTLEMENT: ["EXTERNAL_PREDICTIONS"],
    }, [claim], ["SOCCERWAY_BACKFILL", "SOCCERWAY_LIVE"]) };
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue(snapshot);
    const state = renderHook(() => useSyncAdminState("2026-10-13", snapshot));
    for (const type of ["SOCCERWAY_BACKFILL", "SOCCERWAY_LIVE", "FOTMOB_SYNC", "PITCHAPI_SYNC", "RESULT_RECOVERY", "FORECAST_REFRESH", "EXTERNAL_PREDICTIONS", "EXTERNAL_PREDICTION_SETTLEMENT"] as const) {
      expect(state.result.current.laneBusy(type)).toBe(false);
    }
    const backfill = vi.spyOn(api, "startSoccerwayBackfill").mockResolvedValue(queued);
    const fotmob = vi.fn(async () => ({ ...active, sync_type: "FOTMOB_SYNC" as const }));
    const scope = { from_date: "2023-07-01", date: "2026-01-31" };
    vi.spyOn(api, "syncRun").mockResolvedValue({ ...active, sync_type: "FOTMOB_SYNC" });
    await act(async () => { await state.result.current.start("FOTMOB_SYNC", fotmob); });
    expect(fotmob).toHaveBeenCalledOnce();
    status.mockResolvedValue({ ...snapshot, runs: [queued, background, { ...active, sync_type: "FOTMOB_SYNC" }] });
    await act(async () => { await state.result.current.startSoccerway("SOCCERWAY_BACKFILL", scope); });
    expect(backfill).toHaveBeenCalledExactlyOnceWith(scope);
    expect(state.result.current.active.find((run) => run.run_id === "manual")?.queue_position).toBe(1);
    status.mockResolvedValue({ ...snapshot, runs: [started, { ...background, status: "SUCCEEDED" }] });
    FakeEventSource.latest().emit("change", runChange(2, "manual", "RUNNING"));
    await settle(600);
    expect(state.result.current.active.find((run) => run.run_id === "manual")?.status).toBe("RUNNING");
  });
  it("keeps the last status through one failed background reload", async () => {
    vi.useFakeTimers();
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue(response);
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await settle(); await settle();
    status.mockRejectedValue(new TypeError("Failed to fetch"));
    FakeEventSource.latest().emit("reset", { scope: "admin:sync", reason: "retention_gap", checkpoint: "v1;admin:sync=9" });
    await settle(600);
    expect(state.result.current.error).toBeNull();
    expect(state.result.current.active).toHaveLength(1);
    FakeEventSource.latest().emit("reset", { scope: "admin:sync", reason: "retention_gap", checkpoint: "v1;admin:sync=9" });
    await settle(600);
    expect(state.result.current.error).toBe("Could not reach the MatchForge API. It may be restarting; retry in a moment.");
    status.mockResolvedValue(response);
    await act(async () => { await state.result.current.reload(); });
    expect(state.result.current.error).toBeNull();
  });
  it("keeps the last coverage while the backend computes a new one", async () => {
    const computing = parseSyncRuns({ runs: [], coverage: null, coverage_status: "COMPUTING", coverage_computed_at: null });
    expect(computing.coverage).toBeNull();
    expect(() => parseSyncRuns({ runs: [], coverage: null, coverage_status: "STALE" })).toThrow(/coverage_status/);
    const status = vi.spyOn(api, "syncRuns").mockResolvedValue({ ...response, runs: [] });
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await state.result.current.reload(); });
    expect(state.result.current.coverage).not.toBeNull();
    status.mockResolvedValue(computing);
    await act(async () => { await state.result.current.reload(); });
    expect(state.result.current.coverage).toEqual(response.coverage);
    expect(state.result.current.error).toBeNull();
  });
  it("preserves valid syncRuns when fetching a missing active run fails", async () => {
    const newer = { ...active, run_id: "newer", status: "SUCCEEDED" as const, finished_at: "2026-10-13T10:02:00Z" };
    const status = vi.spyOn(api, "syncRuns").mockResolvedValueOnce(response).mockResolvedValueOnce({ ...response, runs: [newer] });
    vi.spyOn(api, "syncRun").mockRejectedValueOnce(new ApiError("gone", 404));
    const state = renderHook(() => useSyncAdminState("2026-10-13"));
    await act(async () => { await Promise.resolve(); });
    expect(state.result.current.active).toHaveLength(1);
    await act(async () => { await state.result.current.reload(); });
    expect(status).toHaveBeenCalledTimes(2);
    expect(state.result.current.error).toBeNull();
    expect(state.result.current.runs.some((run) => run.run_id === "newer")).toBe(true);
  });
});
