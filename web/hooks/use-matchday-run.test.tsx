import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { rememberRun, storedRun } from "@/lib/persisted-run";
import { useMatchdayRun } from "./use-matchday-run";

afterEach(() => { cleanup(); window.sessionStorage.clear(); });

it("polls an active matchday run, clears its stored ID, and reports affected days", async () => {
  const date = "2026-12-10";
  const finished = vi.fn();
  const actions = {
    storageKey: "test-matchday-run", pollMs: 5, watchMs: 1000, errorMessage: "Run failed.",
    start: vi.fn(async () => ({ run_id: "run-1", status: "RUNNING", result: { affected_dates: [date] } })),
    poll: vi.fn(async () => ({ run_id: "run-1", status: "SUCCEEDED", result: { affected_dates: [date, "2026-12-11"] } })),
    isFinished: (run: { status: string }) => run.status === "SUCCEEDED",
  };
  const { result } = renderHook(() => useMatchdayRun(date, finished, actions));
  await act(async () => {});
  act(() => result.current.start());
  await waitFor(() => expect(result.current.watch?.state.kind).toBe("finished"));
  expect(actions.poll).toHaveBeenCalled();
  expect(finished).toHaveBeenCalledWith([date, "2026-12-11"]);
  expect(storedRun(actions.storageKey, date)).toBeNull();
});

it("silently clears a completed run when rejoining after navigation", async () => {
  const date = "2026-12-10";
  const finished = vi.fn();
  rememberRun("test-rejoin", date, "run-2");
  const actions = {
    storageKey: "test-rejoin", pollMs: 5, watchMs: 1000, errorMessage: "Run failed.",
    start: vi.fn(async () => ({ run_id: "run-2", status: "RUNNING" })),
    poll: vi.fn(async () => ({ run_id: "run-2", status: "SUCCEEDED", result: { affected_dates: [date] } })),
    isFinished: (run: { status: string }) => run.status === "SUCCEEDED",
  };
  const { result } = renderHook(() => useMatchdayRun(date, finished, actions));
  await waitFor(() => expect(storedRun(actions.storageKey, date)).toBeNull());
  expect(actions.poll).toHaveBeenCalled();
  expect(actions.start).not.toHaveBeenCalled();
  expect(result.current.watch).toBeNull();
  expect(finished).not.toHaveBeenCalled();
});
