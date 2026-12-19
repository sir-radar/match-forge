import { act, cleanup, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ScoreRefreshButton, useScoreRefresh } from "@/components/score-refresh-button";
import { formatSeasonStartYear, parseScoreRefresh, scoreRefreshHasWarnings, scoreRefreshMessage, scoreRefreshPollDelay } from "@/lib/score-refresh";

const run = (status: string, extra: Record<string, unknown> = {}) => ({ run_id: "run-1", status, date: "2026-11-29", timezone: "Africa/Lagos", reused: false, requested_at: "2026-11-29T20:00:00Z", finished_at: null, ...extra });
const json = (payload: unknown, status = 200) => new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });

type Route = (url: string, init?: RequestInit) => Response | Promise<Response>;
// Routes by method and path, so the page's rejoin lookup never consumes another reply.
function routedFetch(routes: { lookup?: Route; start?: Route; poll?: Route }) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "POST") return (routes.start ?? (() => json({}, 500)))(url, init);
    if (/\/v1\/score-refresh\?/.test(url)) return (routes.lookup ?? (() => new Response(null, { status: 204 })))(url, init);
    return (routes.poll ?? (() => json({}, 500)))(url, init);
  });
}

function memoryStorage(): Storage {
  const items = new Map<string, string>();
  return {
    get length() { return items.size; },
    clear: () => items.clear(),
    getItem: (key) => items.get(key) ?? null,
    key: (index) => [...items.keys()][index] ?? null,
    removeItem: (key) => { items.delete(key); },
    setItem: (key, value) => { items.set(key, String(value)); },
  };
}

describe("score refresh", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-11-30T12:00:00Z"));
    Object.defineProperty(window, "localStorage", { value: memoryStorage(), configurable: true });
  });
  afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("starts one all-competition refresh, shows its scope and progress, and reloads the day when finished", async () => {
    const polls = [
      json(run("RUNNING", { progress: { phase: "PROVIDERS", fixtures_in_scope: 31, providers_total: 4, providers_completed: 2 } })),
      json(run("SUCCEEDED", { recovered: 3, states: { VERIFIED: 20, UNRESOLVED: 1 }, result: { outcome: "COMPLETE", refreshed: 3, no_new_score: 17, unresolved: 1, providers_total: 4, providers_failed: 0 } })),
    ];
    const fetchMock = routedFetch({ start: () => json(run("RUNNING"), 202), poll: () => polls.shift()! });
    vi.stubGlobal("fetch", fetchMock);
    const onFinished = vi.fn();
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", onFinished, ["f1", "f2"]));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { result.current.start(); });
    expect(result.current.running).toBe(true);
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST")!;
    expect(JSON.parse(String(post[1]!.body))).toEqual({ date: "2026-11-29", timezone: expect.any(String), fixture_ids: ["f1", "f2"] });
    expect(window.localStorage.getItem("mf-score-refresh-v2")).toContain("run-1");
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(result.current.message).toBe("Refreshing awaiting-result scores · all competitions, 29 Nov 2026 · checking score providers · 31 awaiting-result fixtures · 2 of 4 providers done");
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    expect(result.current.running).toBe(false);
    expect(result.current.message).toBe("3 scores updated · 17 with no new score · 1 still unresolved");
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(window.localStorage.getItem("mf-score-refresh-v2")).not.toContain("run-1");
  });

  it("rejoins the running refresh after a reload instead of starting another", async () => {
    window.localStorage.setItem("mf-score-refresh-v2", JSON.stringify({ "2026-11-29|*": "run-1" }));
    const fetchMock = routedFetch({ poll: () => json(run("RUNNING", { progress: { phase: "EVIDENCE", fixtures_in_scope: 12 } })) });
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", vi.fn()));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(result.current.running).toBe(true);
    expect(result.current.message).toMatch(/applying stored scores · 12 awaiting-result fixtures/);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("asks the server for a running refresh of the day when this browser started none", async () => {
    const fetchMock = routedFetch({ lookup: () => json(run("RUNNING", { reused: true })) , poll: () => json(run("RUNNING")) });
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", vi.fn()));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/v1\/score-refresh\?date=2026-11-29/);
    expect(result.current.running).toBe(true);
    expect(result.current.message).toMatch(/joined the refresh already running/);
  });

  it("never shows a report on another day and stops watching on navigation", async () => {
    const fetchMock = routedFetch({ start: () => json(run("RUNNING"), 202), poll: () => json(run("RUNNING")) });
    vi.stubGlobal("fetch", fetchMock);
    const onFinished = vi.fn();
    const { result, rerender } = renderHook(({ day }) => useScoreRefresh(day, onFinished), { initialProps: { day: "2026-11-29" } });
    await act(async () => { result.current.start(); });
    expect(result.current.message).not.toBe("");
    rerender({ day: "2026-11-28" });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(result.current.message).toBe("");
    expect(result.current.running).toBe(false);
    const calls = fetchMock.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(fetchMock.mock.calls.length).toBe(calls);
    expect(onFinished).not.toHaveBeenCalled();
  });

  it("reports a busy or failed refresh without breaking the page", async () => {
    vi.stubGlobal("fetch", routedFetch({ start: () => json({ error: "another matchday's score refresh is running; try again shortly" }, 409) }));
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", vi.fn()));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { result.current.start(); });
    expect(result.current.message).toMatch(/try again shortly/);
    expect(result.current.running).toBe(false);
  });

  it("states its all-competition scope and what it does, and is disabled for future days", () => {
    render(<ScoreRefreshButton control={{ date: "2026-12-02", future: true, running: false, message: "", feedbackKey: null, tone: "info", start: vi.fn() }} />);
    expect(screen.getByRole("button", { name: "No scores to refresh for a future day" })).toBeDisabled();
    cleanup();
    render(<ScoreRefreshButton control={{ date: "2026-11-29", future: false, running: false, message: "", feedbackKey: null, tone: "info", start: vi.fn() }} />);
    const button = screen.getByRole("button", { name: "Refresh all scores" });
    expect(button.getAttribute("title")).toMatch(/every competition.*Does not acquire new fixtures or competitions/);
    expect(button.getAttribute("title")).not.toMatch(/reconcil/i);
  });

  it("reports a partial refresh and an unreachable-provider refresh without diagnostics", () => {
    const partial = parseScoreRefresh(run("SUCCEEDED", { recovered: 2, provider_errors: { soccerway: "HTTP 503" }, result: { outcome: "PARTIAL", refreshed: 2, unresolved_associations: 1, providers_failed: 1, providers_total: 3 } }));
    expect(scoreRefreshMessage(partial)).toBe("2 scores updated · 1 provider result not matched to a fixture · 1 provider unavailable — partial refresh");
    expect(JSON.stringify(partial)).not.toMatch(/503/);
    expect(scoreRefreshMessage(parseScoreRefresh(run("SUCCEEDED", { result: { outcome: "FAILED", providers_failed: 3 } })))).toMatch(/No score provider could be reached/);
    expect(parseScoreRefresh(run("SUCCEEDED", { result: { outcome: "BOGUS" } })).result).toBeUndefined();
  });

  it("parses only well-formed refresh responses", () => {
    expect(() => parseScoreRefresh({ run_id: 1 })).toThrow();
    expect(scoreRefreshMessage(parseScoreRefresh(run("SUCCEEDED", { recovered: 1 })))).toBe("1 score updated");
    expect(scoreRefreshMessage(parseScoreRefresh(run("FAILED")))).toMatch(/could not finish/);
  });

  it("transitions to watch_timeout when the watch expires so the button is never stuck disabled", async () => {
    vi.stubGlobal("fetch", routedFetch({ start: () => json(run("RUNNING"), 202), poll: () => json(run("RUNNING")) }));
    const onFinished = vi.fn();
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", onFinished));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { result.current.start(); });
    expect(result.current.running).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000 + 10_000); });
    expect(result.current.running).toBe(false);
    expect(result.current.message).toMatch(/still running in the background/i);
    expect(onFinished).not.toHaveBeenCalled();
  });

  it("polls with backoff and shows seasons by their starting year", () => {
    expect([0, 1, 2, 3, 9].map(scoreRefreshPollDelay)).toEqual([2000, 3000, 5000, 8000, 8000]);
    expect(formatSeasonStartYear("2026/2027")).toBe("2026");
    expect(formatSeasonStartYear("2025/2026")).toBe("2025");
    expect(formatSeasonStartYear("2024-25")).toBe("2024");
    expect(formatSeasonStartYear("2026")).toBe("2026");
    expect(formatSeasonStartYear("Apertura 2026")).toBe("Apertura 2026");
  });

  it("separates execution success from incomplete coverage and surfaces consensus/repairs", () => {
    const parsed = parseScoreRefresh(run("SUCCEEDED", {
      recovered: 2,
      execution_status: "SUCCEEDED",
      coverage_status: "INCOMPLETE",
      result: {
        outcome: "COMPLETE",
        execution_status: "SUCCEEDED",
        coverage_status: "INCOMPLETE",
        refreshed: 2,
        consensus_applied: 1,
        waiting_for_verification: 1,
        waiting_for_repair: 1,
      },
      repairs: [
        { worker: "VERIFY_RESULT_CONFLICT", status: "DISPATCHED", run_id: "r1" },
        { worker: "COVERAGE_GAP_REPAIR", status: "ALREADY_ACTIVE", run_id: "r2" },
      ],
      fixture_outcomes: {
        f1: { disposition: "CONSENSUS_APPLIED", consensus_applied: true, reason: "Majority consensus applied; awaiting verification" },
      },
    }));
    expect(parsed.execution_status).toBe("SUCCEEDED");
    expect(parsed.coverage_status).toBe("INCOMPLETE");
    expect(scoreRefreshHasWarnings(parsed)).toBe(true);
    expect(scoreRefreshMessage(parsed)).toBe(
      "2 scores updated · 1 consensus score awaiting verification · 1 background repair queued · 1 background repair active"
    );
  });

  it("shows a clear no-op message without calling the API when 0 fixtures are awaiting results", async () => {
    const fetchMock = routedFetch({ start: () => json(run("RUNNING"), 202) });
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderHook(() => useScoreRefresh("2026-11-29", vi.fn(), []));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { result.current.start(); });
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    expect(result.current.running).toBe(false);
    expect(result.current.tone).toBe("info");
    expect(result.current.message).toBe("No fixtures are currently awaiting results for this day.");
  });

  it("displays representative fixture names for problem fixtures and caps long lists", () => {
    const parsed = parseScoreRefresh(run("SUCCEEDED", {
      recovered: 76,
      result: { outcome: "PARTIAL", selected: 80, resolved: 76, refreshed: 76, unresolved: 4, failed: 4, providers_total: 4, providers_failed: 1 },
      problem_fixtures: [
        { fixture_id: "f1", fixture_name: "Arsenal vs Chelsea", disposition: "PROVIDER_UNAVAILABLE" },
        { fixture_id: "f2", fixture_name: "Roma vs Lazio", disposition: "PROVIDER_UNAVAILABLE" },
        { fixture_id: "f3", fixture_name: "Porto vs Braga", disposition: "NO_PROVIDER_RECORD" },
        { fixture_id: "f4", fixture_name: "Lyon vs Nice", disposition: "NO_PROVIDER_RECORD" },
      ],
    }));
    const msg = scoreRefreshMessage(parsed);
    expect(msg).toContain("80 awaiting-result fixtures checked");
    expect(msg).toContain("76 scores updated");
    expect(msg).toContain("4 failed");
    expect(msg).toContain("Affected: Arsenal vs Chelsea, Roma vs Lazio, Porto vs Braga (+1 more)");
  });

  it("includes concise unresolved reason breakdowns in the refresh message", () => {
    const parsed = parseScoreRefresh(run("SUCCEEDED", {
      recovered: 1,
      result: { outcome: "PARTIAL", selected: 4, resolved: 1, refreshed: 1, unresolved: 3, failed: 0, providers_total: 3, providers_failed: 0 },
      problem_fixtures: [
        { fixture_id: "f1", fixture_name: "A vs B", disposition: "NO_PROVIDER_RECORD", reason: "No active score provider has a verified mapping for this fixture" },
        { fixture_id: "f2", fixture_name: "C vs D", disposition: "PROVIDER_UNAVAILABLE", reason: "Fixture is outside active providers' date window" },
        { fixture_id: "f3", fixture_name: "E vs F", disposition: "PROVIDER_HAS_NO_SCORE", reason: "Provider has not published a score yet" },
      ],
    }));
    const msg = scoreRefreshMessage(parsed);
    expect(msg).toContain("Reasons: 1 no provider mapping, 1 outside provider window, 1 no score published yet");
    expect(msg).toContain("Affected: A vs B, C vs D, E vs F");
  });
});
