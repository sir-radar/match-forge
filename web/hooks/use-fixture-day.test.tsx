import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Fixture, FixtureDay, FixtureGroup } from "@/lib/contracts";

const fixtureDay = vi.fn<(query: URLSearchParams, signal?: AbortSignal) => Promise<FixtureDay>>();
vi.mock("@/lib/api", () => ({ api: { fixtureDay: (query: URLSearchParams, signal?: AbortSignal) => fixtureDay(query, signal) } }));

class FakeSource {
  static instances: FakeSource[] = [];
  closed = false;
  readyState = 0;
  handlers = new Map<string, ((event: Event) => void)[]>();
  constructor(readonly url: string) { FakeSource.instances.push(this); }
  addEventListener(name: string, handler: (event: Event) => void) { this.handlers.set(name, [...(this.handlers.get(name) ?? []), handler]); }
  close() { this.closed = true; }
  emit(name: string, data: unknown) { for (const handler of this.handlers.get(name) ?? []) handler(new MessageEvent(name, { data: JSON.stringify(data) })); }
}
vi.stubGlobal("EventSource", FakeSource);

const { useFixtureDay, mergeFixtures } = await import("@/hooks/use-fixture-day");

const competition = { id: "c1", name: "League", country: "England", continent: "Europe" } as FixtureGroup["competition"];
const fixture = (id: string, version: number, extra: Partial<Fixture> = {}) => ({ id, version, kickoff_at: "2026-11-15T15:00:00Z", status: "LIVE", home_score: 0, away_score: 0, stale_after: null, ...extra }) as Fixture;
const day = (fixtures: Fixture[], checkpoint: string | null = "v1;fixtures:2026-11-15=4"): FixtureDay => ({ groups: [{ competition, fixtures }], checkpoint });
let changeCounter = 0;
const change = (offset: number, version: number, changes = ["score"], payload: Record<string, unknown> = {}, invalidates = ["fixture", "live"]) => ({
  schema_version: 1, change_id: `change-${offset}-${version}-${++changeCounter}`, scope: "fixtures:2026-11-15", offset, entity_type: "fixture", entity_id: "f1",
  version, previous_version: version - 1, changes, invalidates, payload, published_at: "2026-11-15T15:30:00Z",
});

async function flush(ms = 0) { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); }
// Resolves the snapshot, renders, then opens the coalesced connection.
async function settle() { await flush(1); await flush(1); }

describe("useFixtureDay", () => {
  beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date("2026-11-15T15:39:05Z")); fixtureDay.mockReset(); FakeSource.instances = []; });
  // The tab's manager is shared: unmount and let its pending reconnect run.
  afterEach(async () => { cleanup(); await vi.runOnlyPendingTimersAsync(); vi.useRealTimers(); });

  it("subscribes from the snapshot checkpoint and reloads only the changed fixture", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1), fixture("f2", 1, { status: "FINISHED" })]));
    const { result, unmount } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    expect(fixtureDay).toHaveBeenCalledTimes(1);
    const source = FakeSource.instances.at(-1)!;
    expect(decodeURIComponent(source.url)).toBe("/api/events?scopes=fixtures:2026-11-15&checkpoint=v1;fixtures:2026-11-15=4");
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 2, { status: "FINISHED", home_score: 1 })]));
    const duplicate = change(5, 2);
    source.emit("change", duplicate);
    source.emit("change", duplicate);
    await flush(300);
    expect(fixtureDay).toHaveBeenCalledTimes(2);
    expect(fixtureDay.mock.calls[1][0].get("fixtures")).toBe("f1");
    expect(result.current.data![0].fixtures.map((item) => [item.id, item.home_score])).toEqual([["f1", 1], ["f2", 0]]);
    // Verified finals do not need safety snapshots.
    await flush(10 * 60_000);
    expect(fixtureDay).toHaveBeenCalledTimes(2);
    unmount();
    expect(source.closed).toBe(true);
  });

  it("keeps every returned occurrence after a live refresh", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1), fixture("f2", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    fixtureDay.mockResolvedValueOnce(day([
      fixture("f1", 2, { home_score: 1 }),
      fixture("f1", 2, { home_score: 2 }),
    ]));
    FakeSource.instances.at(-1)!.emit("change", change(5, 2));
    await flush(300);
    expect(result.current.data![0].fixtures.map(({ id, home_score }) => [id, home_score]))
      .toEqual([["f1", 1], ["f1", 2], ["f2", 0]]);
  });

  it("never lets an older response replace a newer event version", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    const source = FakeSource.instances.at(-1)!;
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 2, { home_score: 1 })]));
    source.emit("change", change(5, 3));
    await flush(300);
    expect(result.current.data![0].fixtures[0].home_score).toBe(1);
    // The response lagged the event, so exactly one more targeted reload follows.
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 3, { status: "FINISHED", home_score: 2 })]));
    await flush(1000);
    expect(fixtureDay).toHaveBeenCalledTimes(3);
    expect(result.current.data![0].fixtures[0]).toMatchObject({ version: 3, status: "FINISHED" });
    expect(mergeFixtures(result.current.data!, day([fixture("f1", 2)]).groups, new Set(["f1"]))[0].fixtures[0].version).toBe(3);
  });

  it("patches freshness in place, removes a fixture that left the day and reloads once on reset", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1), fixture("f2", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    const source = FakeSource.instances.at(-1)!;
    source.emit("change", change(5, 2, ["freshness"], { stale_after: "2026-11-15T15:40:00Z", last_fetched_at: "2026-11-15T15:39:00Z" }, []));
    await flush(300);
    expect(fixtureDay).toHaveBeenCalledTimes(1);
    expect(result.current.data![0].fixtures[0]).toMatchObject({ stale_after: "2026-11-15T15:40:00Z", freshness: "FRESH" });
    fixtureDay.mockResolvedValueOnce(day([], "v1;fixtures:2026-11-15=6"));
    source.emit("change", change(6, 3, ["kickoff"]));
    await flush(300);
    expect(result.current.data![0].fixtures.map((item) => item.id)).toEqual(["f2"]);
    fixtureDay.mockResolvedValueOnce(day([fixture("f2", 4)]));
    source.emit("reset", { scope: "fixtures:2026-11-15", reason: "retention_gap", checkpoint: "v1;fixtures:2026-11-15=90" });
    await flush(1);
    expect(fixtureDay).toHaveBeenCalledTimes(3);
    expect(fixtureDay.mock.calls[2][0].get("fixtures")).toBeNull();
    expect(result.current.data![0].fixtures[0].version).toBe(4);
  });

  it("retries a failed targeted request even when the stream remains open", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    const source = FakeSource.instances.at(-1)!;
    fixtureDay.mockRejectedValueOnce(new Error("Unavailable"));
    source.emit("change", change(5, 2));
    await flush(300);
    expect(result.current.data![0].fixtures[0].home_score).toBe(0);
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 2, { home_score: 1 })]));
    await flush(2000);
    expect(fixtureDay.mock.calls[2][0].get("fixtures")).toBe("f1");
    expect(result.current.data![0].fixtures[0].home_score).toBe(1);
  });

  it("refreshes the existing snapshot after a persisted page restore", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const onRecovered = vi.fn();
    const { result } = renderHook(() => useFixtureDay("2026-11-15", undefined, onRecovered));
    await settle();
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 2, { home_score: 1 })], "v1;fixtures:2026-11-15=5"));
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    await flush(1);
    expect(fixtureDay.mock.calls[1][0].get("fixtures")).toBeNull();
    expect(result.current.data![0].fixtures[0].home_score).toBe(1);
    expect(onRecovered).toHaveBeenCalledOnce();
  });

  it("keeps a fixture when an older targeted snapshot omits it", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    const source = FakeSource.instances.at(-1)!;
    fixtureDay.mockResolvedValueOnce(day([]));
    source.emit("change", change(5, 2, ["kickoff"]));
    await flush(300);
    expect(result.current.data![0].fixtures).toHaveLength(1);
    fixtureDay.mockResolvedValueOnce(day([], "v1;fixtures:2026-11-15=5"));
    await flush(2000);
    expect(result.current.data).toEqual([]);
  });

  it("checks active fixtures when there are no events and the connection is unhealthy", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 2, { home_score: 1 })]));
    await flush(37_500);
    expect(fixtureDay.mock.calls[1][0].get("fixtures")).toBeNull();
    expect(result.current.data![0].fixtures[0].home_score).toBe(1);
  });

  it("switches scope on a date change without receiving the old day", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result, rerender } = renderHook(({ date }) => useFixtureDay(date), { initialProps: { date: "2026-11-15" } });
    await settle();
    const first = FakeSource.instances.at(-1)!;
    fixtureDay.mockResolvedValueOnce(day([fixture("f9", 1)], "v1;fixtures:2026-11-16=2"));
    rerender({ date: "2026-11-16" });
    await settle();
    const second = FakeSource.instances.at(-1)!;
    expect(first.closed).toBe(true);
    expect(decodeURIComponent(second.url)).toBe("/api/events?scopes=fixtures:2026-11-16&checkpoint=v1;fixtures:2026-11-16=2");
    first.emit("change", change(5, 2));
    await flush(300);
    expect(fixtureDay).toHaveBeenCalledTimes(2);
    expect(result.current.data![0].fixtures[0].id).toBe("f9");
  });

  it("flushes pending SSE fixture updates when the tab becomes visible again", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await settle();
    const source = FakeSource.instances.at(-1)!;
    const hiddenSpy = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    try {
      source.emit("change", change(5, 2));
      await flush(300);
      expect(fixtureDay).toHaveBeenCalledTimes(1);

      fixtureDay.mockResolvedValueOnce(day([fixture("f1", 2, { home_score: 2 })]));
      hiddenSpy.mockReturnValue(false);
      document.dispatchEvent(new Event("visibilitychange"));
      await flush(1);
      expect(fixtureDay).toHaveBeenCalledTimes(2);
      expect(fixtureDay.mock.calls[1][0].get("fixtures")).toBe("f1");
      expect(result.current.data![0].fixtures[0].home_score).toBe(2);
    } finally {
      hiddenSpy.mockRestore();
    }
  });

  it("aborts superseded date requests and ignores out-of-order responses during rapid navigation", async () => {
    const signals: AbortSignal[] = [];
    const resolvers: Array<(value: FixtureDay) => void> = [];
    fixtureDay.mockImplementation((_query, signal) => {
      signals.push(signal!);
      return new Promise<FixtureDay>((resolve) => { resolvers.push(resolve); });
    });

    const { result, rerender } = renderHook(({ date }) => useFixtureDay(date), { initialProps: { date: "2026-11-15" } });
    await flush(1);
    rerender({ date: "2026-11-16" });
    await flush(1);
    rerender({ date: "2026-11-17" });
    await flush(1);

    expect(signals).toHaveLength(3);
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(true);
    expect(signals[2].aborted).toBe(false);

    // Resolve out of order: first and second arrive late, third arrives last.
    resolvers[0](day([fixture("old-1", 1)], "v1;fixtures:2026-11-15=1"));
    resolvers[1](day([fixture("old-2", 1)], "v1;fixtures:2026-11-16=1"));
    await flush(1);
    expect(result.current.data).toBeNull();

    resolvers[2](day([fixture("target-3", 1)], "v1;fixtures:2026-11-17=1"));
    await settle();
    expect(result.current.loadedDate).toBe("2026-11-17");
    expect(result.current.data![0].fixtures[0].id).toBe("target-3");
  });

  it("retries transient snapshot failures with bounded backoff and succeeds", async () => {
    fixtureDay
      .mockRejectedValueOnce(new Error("network error"))
      .mockRejectedValueOnce(Object.assign(new Error("upstream 503"), { status: 503 }))
      .mockResolvedValueOnce(day([fixture("f1", 1)]));

    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await flush(1);
    expect(fixtureDay).toHaveBeenCalledTimes(1);
    expect(result.current.loading).toBe(true);
    expect(result.current.error).toBeNull();

    await flush(250);
    expect(fixtureDay).toHaveBeenCalledTimes(2);
    await flush(500);
    await settle();
    expect(fixtureDay).toHaveBeenCalledTimes(3);
    expect(result.current.error).toBeNull();
    expect(result.current.loadedDate).toBe("2026-11-15");
    expect(result.current.data![0].fixtures[0].id).toBe("f1");
  });

  it("clears previous day into loading state on date change, formats timeout errors cleanly, and recovers on retry", async () => {
    fixtureDay.mockResolvedValueOnce(day([fixture("f1", 1)]));
    const { result, rerender } = renderHook(({ date }) => useFixtureDay(date), { initialProps: { date: "2026-11-15" } });
    await settle();
    expect(result.current.loadedDate).toBe("2026-11-15");

    const timeoutErr = new DOMException("signal timed out", "TimeoutError");
    fixtureDay.mockRejectedValue(timeoutErr);
    rerender({ date: "2026-11-14" });
    expect(result.current.loading).toBe(true);
    expect(result.current.refreshing).toBe(false);
    expect(result.current.loadedDate).toBeNull();
    expect(result.current.data).toBeNull();

    await flush(1);
    await flush(250);
    await flush(500);
    await flush(1);

    expect(fixtureDay).toHaveBeenCalledTimes(4); // 1 initial + 1 new date + 2 bounded retries
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBe("Fixture request timed out. Please retry.");
    expect(result.current.loadedDate).toBeNull();
    expect(result.current.data).toBeNull();

    let resolveRetry!: (value: FixtureDay) => void;
    fixtureDay.mockImplementationOnce(() => new Promise<FixtureDay>((resolve) => { resolveRetry = resolve; }));
    act(() => { result.current.retry(); });
    await flush(1);
    expect(result.current.loading).toBe(true);
    expect(result.current.error).toBeNull();
    resolveRetry(day([fixture("f2", 1)], "v1;fixtures:2026-11-14=1"));
    await settle();
    expect(result.current.loading).toBe(false);
    expect(result.current.loadedDate).toBe("2026-11-14");
    expect(result.current.data![0].fixtures[0].id).toBe("f2");
  });

  it("loads an unvisited day from scratch and shows a visited day at once while it reloads", async () => {
    let resolveNext!: (value: FixtureDay) => void;
    fixtureDay
      .mockResolvedValueOnce({ groups: [], checkpoint: "v1;fixtures:2026-11-15=0" })
      .mockImplementationOnce(() => new Promise<FixtureDay>((resolve) => { resolveNext = resolve; }));

    const { result, rerender } = renderHook(({ date }) => useFixtureDay(date), { initialProps: { date: "2026-11-15" } });
    await settle();
    expect(result.current.data).toEqual([]);
    expect(result.current.loading).toBe(false);

    rerender({ date: "2026-11-16" });
    expect(result.current.loading).toBe(true);
    expect(result.current.data).toBeNull();
    await flush(1);
    expect(result.current.loading).toBe(true);
    expect(result.current.data).toBeNull();

    resolveNext(day([fixture("f-16", 1)], "v1;fixtures:2026-11-16=1"));
    await settle();
    expect(result.current.loading).toBe(false);
    expect(result.current.loadedDate).toBe("2026-11-16");
    expect(result.current.data![0].fixtures[0].id).toBe("f-16");

    let resolveBack!: (value: FixtureDay) => void;
    fixtureDay.mockReset().mockImplementationOnce(() => new Promise<FixtureDay>((resolve) => { resolveBack = resolve; }));
    rerender({ date: "2026-11-15" });
    await flush(1);
    expect(result.current).toMatchObject({ loading: false, refreshing: true, loadedDate: "2026-11-15", data: [] });
    resolveBack(day([fixture("f1", 1)]));
    await settle();
    expect(result.current.refreshing).toBe(false);
    expect(result.current.data![0].fixtures[0].id).toBe("f1");
  });

  it("prefetches one day at a time and asks for the latest data only when the stream cannot replay", async () => {
    fixtureDay.mockImplementation(async (query) => ({ groups: [], checkpoint: `v1;fixtures:${query.get("date")}=1` }));
    const { result, rerender } = renderHook(({ date }) => useFixtureDay(date), { initialProps: { date: "2026-11-15" } });
    await settle();
    expect(fixtureDay.mock.calls[0][0].get("fresh")).toBeNull();
    act(() => { result.current.prefetch("2026-11-17"); result.current.prefetch("2026-11-16"); });
    expect(fixtureDay.mock.calls[1][1]!.aborted).toBe(true);
    await flush(1);
    rerender({ date: "2026-11-16" });
    await flush(1);
    expect(result.current.data).toEqual([]);
    FakeSource.instances.at(-1)!.emit("reset", { scope: "fixtures:2026-11-16", reason: "retention_gap", checkpoint: "v1;fixtures:2026-11-16=90" });
    await flush(1);
    expect(fixtureDay.mock.calls.at(-1)![0].get("fresh")).toBe("true");
  });

  it("distinguishes genuinely empty dates from failures", async () => {
    fixtureDay.mockResolvedValueOnce({ groups: [], checkpoint: "v1;fixtures:2026-11-10=0" });
    const { result } = renderHook(() => useFixtureDay("2026-11-10"));
    await settle();
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.loadedDate).toBe("2026-11-10");
    expect(result.current.data).toEqual([]);
  });

  it("retries immediately on online event after snapshot failure", async () => {
    fixtureDay
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(day([fixture("recovered", 1)]));

    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await flush(1);
    await flush(250);
    await flush(500);
    await flush(1);

    expect(result.current.error).toBe("offline");
    expect(fixtureDay).toHaveBeenCalledTimes(3);

    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
    });
    await settle();

    expect(fixtureDay).toHaveBeenCalledTimes(4);
    expect(result.current.error).toBeNull();
    expect(result.current.loadedDate).toBe("2026-11-15");
    expect(result.current.data![0].fixtures[0].id).toBe("recovered");
  });

  it("does not interrupt in-progress foreground retry backoff with background refresh", async () => {
    fixtureDay
      .mockRejectedValueOnce(Object.assign(new Error("upstream 503"), { status: 503 }))
      .mockResolvedValueOnce(day([fixture("f-ok", 1)]));

    const { result } = renderHook(() => useFixtureDay("2026-11-15"));
    await flush(1);
    expect(fixtureDay).toHaveBeenCalledTimes(1);

    // Trigger background refresh while retry timer (250ms) is pending.
    await act(async () => { result.current.refresh(); });
    expect(fixtureDay).toHaveBeenCalledTimes(1);

    await flush(250);
    await settle();
    expect(fixtureDay).toHaveBeenCalledTimes(2);
    expect(result.current.loadedDate).toBe("2026-11-15");
    expect(result.current.data![0].fixtures[0].id).toBe("f-ok");
  });
});
