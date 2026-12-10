import { act, cleanup, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ScoreRefreshButton, useScoreRefresh } from "@/components/score-refresh-button";
import { parseScoreRefresh, scoreRefreshMessage } from "@/lib/score-refresh";

const run = (status: string, extra: Record<string, unknown> = {}) => ({ run_id: "run-1", status, date: "2026-11-29", timezone: "Africa/Lagos", reused: false, requested_at: "2026-11-29T20:00:00Z", finished_at: null, ...extra });
const json = (payload: unknown, status = 200) => new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });

describe("score refresh", () => {
  beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }); vi.setSystemTime(new Date("2026-11-30T12:00:00Z")); });
  afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("starts one matchday refresh, follows it and reloads the day when finished", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(json(run("RUNNING"), 202))
      .mockResolvedValueOnce(json(run("SUCCEEDED", { recovered: 3, states: { VERIFIED: 20, UNRESOLVED: 1, CONFLICTING: 1 } })));
    vi.stubGlobal("fetch", fetchMock);
    const onFinished = vi.fn();
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", onFinished));
    await act(async () => { result.current.start(); });
    expect(result.current.running).toBe(true);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/v1\/score-refresh$/);
    expect(JSON.parse(init.body)).toEqual({ date: "2026-11-29", timezone: expect.any(String) });
    await act(async () => { await vi.advanceTimersByTimeAsync(1600); });
    expect(result.current.running).toBe(false);
    expect(result.current.message).toBe("3 scores recovered · 1 still missing · 1 conflicting");
    expect(onFinished).toHaveBeenCalledTimes(1);
  });

  it("never shows a report on another day and stops watching on navigation", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json(run("RUNNING"), 202));
    vi.stubGlobal("fetch", fetchMock);
    const onFinished = vi.fn();
    const { result, rerender } = renderHook(({ day }) => useScoreRefresh(day, onFinished), { initialProps: { day: "2026-11-29" } });
    await act(async () => { result.current.start(); });
    expect(result.current.message).not.toBe("");
    rerender({ day: "2026-11-28" });
    expect(result.current.message).toBe("");
    expect(result.current.running).toBe(false);
    const calls = fetchMock.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(fetchMock.mock.calls.length).toBe(calls);
    expect(onFinished).not.toHaveBeenCalled();
  });

  it("reports a busy or failed refresh without breaking the page", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ error: "another matchday's score refresh is running; try again shortly" }, 409)));
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", vi.fn()));
    await act(async () => { result.current.start(); });
    expect(result.current.message).toMatch(/try again shortly/);
    expect(result.current.running).toBe(false);
  });

  it("is an accessible icon button, disabled for future days", () => {
    render(<ScoreRefreshButton control={{ date: "2026-12-02", future: true, running: false, message: "", feedbackKey: null, tone: "info", start: vi.fn() }} />);
    const button = screen.getByRole("button", { name: "No scores to refresh for a future day" });
    expect(button).toBeDisabled();
    cleanup();
    render(<ScoreRefreshButton control={{ date: "2026-11-29", future: false, running: false, message: "", feedbackKey: null, tone: "info", start: vi.fn() }} />);
    expect(screen.getByRole("button", { name: "Refresh scores" })).toHaveAttribute("title", "Refresh scores");
  });

  it("parses only well-formed refresh responses", () => {
    expect(() => parseScoreRefresh({ run_id: 1 })).toThrow();
    expect(scoreRefreshMessage(parseScoreRefresh(run("SUCCEEDED", { recovered: 1 })))).toBe("1 score recovered");
    expect(scoreRefreshMessage(parseScoreRefresh(run("FAILED")))).toMatch(/could not finish/);
  });

  it("transitions to watch_timeout when WATCH_MS expires so the button is never stuck disabled", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => json(run("RUNNING"), 202)));
    const onFinished = vi.fn();
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", onFinished));
    await act(async () => { result.current.start(); });
    expect(result.current.running).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(125_000); });
    expect(result.current.running).toBe(false);
    expect(result.current.message).toMatch(/still running in the background/i);
    expect(onFinished).not.toHaveBeenCalled();
  });
});
