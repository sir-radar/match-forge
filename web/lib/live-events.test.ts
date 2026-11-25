import { describe, expect, it } from "vitest";
import { checkpointOffset, LiveEventManager, type LiveListener } from "@/lib/live-events";

class FakeSource {
  readyState = 0;
  closed = false;
  handlers = new Map<string, ((event: Event) => void)[]>();
  constructor(readonly url: string) {}
  addEventListener(name: string, handler: (event: Event) => void) {
    this.handlers.set(name, [...(this.handlers.get(name) ?? []), handler]);
  }
  close() { this.closed = true; }
  emit(name: string, data: unknown = {}) {
    for (const handler of this.handlers.get(name) ?? []) handler(new MessageEvent(name, { data: typeof data === "string" ? data : JSON.stringify(data) }));
  }
}

function harness(enabled = true) {
  const sources: FakeSource[] = [];
  let timers: { id: number; callback: () => void; delay: number }[] = [];
  let next = 0;
  let now = 0;
  const manager = new LiveEventManager({
    createSource: (url) => { const source = new FakeSource(url); sources.push(source); return source as unknown as EventSource; },
    setTimer: (callback, delay) => { timers.push({ id: ++next, callback, delay }); return next; },
    clearTimer: (id) => { timers = timers.filter((timer) => timer.id !== id); },
    random: () => 1,
    now: () => now,
    enabled,
  });
  const run = (maximum = Infinity) => {
    const due = timers.filter((timer) => timer.delay <= maximum);
    timers = timers.filter((timer) => timer.delay > maximum);
    due.forEach((timer) => timer.callback());
    return due.map((timer) => timer.delay);
  };
  return { manager, sources, run, advanceClock: (ms: number) => { now += ms; }, pending: () => timers.map((timer) => timer.delay) };
}

const change = (scope: string, offset: number, id = `${scope}-${offset}`, extra: Record<string, unknown> = {}) => ({
  schema_version: 1, change_id: id, scope, offset, entity_type: "fixture", entity_id: "f1", version: offset,
  previous_version: null, changes: ["score"], invalidates: ["fixture", "future_resource"], payload: { home_score: 0 }, published_at: "2026-11-15T12:00:00Z", ...extra,
});

function listener(): LiveListener & { changes: number[]; resets: number } {
  const value = { changes: [] as number[], resets: 0, onChange: (event: { offset: number }) => { value.changes.push(event.offset); }, onReset: () => { value.resets++; } };
  return value;
}

describe("LiveEventManager", () => {
  it("shares one connection across consumers and resumes from the newest cursor", () => {
    const { manager, sources, run } = harness();
    const day = listener(), panel = listener(), reports = listener();
    manager.subscribe("fixtures:2026-11-15", "v1;fixtures:2026-11-15=4", day);
    manager.subscribe("fixtures:2026-11-15", null, panel);
    manager.subscribe("reports", "v1;reports=2", reports);
    run(0);
    expect(sources).toHaveLength(1);
    expect(decodeURIComponent(sources[0].url)).toBe("/api/events?scopes=fixtures:2026-11-15,reports&checkpoint=v1;fixtures:2026-11-15=4;reports=2");
    sources[0].emit("ready", { checkpoint: "v1;fixtures:2026-11-15=4;reports=2" });
    expect(manager.getStatus()).toBe("live");
    sources[0].emit("change", change("fixtures:2026-11-15", 5));
    expect(day.changes).toEqual([5]);
    expect(panel.changes).toEqual([5]);
    expect(reports.changes).toEqual([]);
  });

  it("ignores duplicates and older offsets, and reports a gap before applying", () => {
    const { manager, sources, run } = harness();
    const day = listener();
    manager.subscribe("fixtures:2026-11-15", "v1;fixtures:2026-11-15=1", day);
    run(0);
    sources[0].emit("change", change("fixtures:2026-11-15", 2));
    sources[0].emit("change", change("fixtures:2026-11-15", 2));
    sources[0].emit("change", change("fixtures:2026-11-15", 1, "older"));
    sources[0].emit("change", change("fixtures:2026-11-15", 5));
    expect(day.changes).toEqual([2, 5]);
    expect(day.resets).toBe(1);
  });

  it("reloads every scope once for an incompatible schema and follows server resets", () => {
    const { manager, sources, run } = harness();
    const day = listener();
    manager.subscribe("fixtures:2026-11-15", "v1;fixtures:2026-11-15=1", day);
    run(0);
    sources[0].emit("change", { ...change("fixtures:2026-11-15", 2), schema_version: 2 });
    expect(day).toMatchObject({ changes: [], resets: 1 });
    sources[0].emit("reset", { scope: "fixtures:2026-11-15", reason: "retention_gap", checkpoint: "v1;fixtures:2026-11-15=40" });
    sources[0].emit("change", change("fixtures:2026-11-15", 40));
    sources[0].emit("change", change("fixtures:2026-11-15", 41));
    expect(day).toMatchObject({ changes: [41], resets: 2 });
  });

  it("drops a scope with its last consumer without leaking its events", () => {
    const { manager, sources, run } = harness();
    const old = listener(), next = listener();
    const leave = manager.subscribe("fixtures:2026-11-15", "v1;fixtures:2026-11-15=1", old);
    run(0);
    leave();
    manager.subscribe("fixtures:2026-11-16", "v1;fixtures:2026-11-16=7", next);
    run(0);
    expect(sources[0].closed).toBe(true);
    expect(decodeURIComponent(sources[1].url)).toBe("/api/events?scopes=fixtures:2026-11-16&checkpoint=v1;fixtures:2026-11-16=7");
    sources[0].emit("change", change("fixtures:2026-11-15", 2));
    sources[1].emit("change", change("fixtures:2026-11-15", 3));
    expect(old.changes).toEqual([]);
    expect(next.changes).toEqual([]);
  });

  it("reconnects with bounded backoff from the delivered checkpoint", () => {
    const { manager, sources, run, pending } = harness();
    manager.subscribe("reports", "v1;reports=1", listener());
    run(0);
    sources[0].emit("change", change("reports", 2));
    const delays: number[] = [];
    for (let attempt = 0; attempt < 8; attempt++) {
      sources.at(-1)!.emit("error");
      expect(manager.getStatus()).toBe("reconnecting");
      delays.push(Math.max(...pending()));
      run();
    }
    expect(delays).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
    expect(decodeURIComponent(sources.at(-1)!.url)).toContain("checkpoint=v1;reports=2");
    sources.at(-1)!.emit("ready", { checkpoint: "v1;reports=2" });
    sources.at(-1)!.emit("error");
    expect(Math.max(...pending())).toBe(1000);
  });

  it("stops while offline, reconnects when online, and replaces a stalled stream", () => {
    const { manager, sources, run, pending } = harness();
    manager.subscribe("reports", null, listener());
    run(0);
    sources[0].emit("ready", { checkpoint: "v1;reports=3" });
    manager.offline();
    expect(sources[0].closed).toBe(true);
    expect(manager.getStatus()).toBe("offline");
    expect(pending()).toEqual([]);
    manager.resume();
    expect(sources).toHaveLength(2);
    expect(decodeURIComponent(sources[1].url)).toContain("checkpoint=v1;reports=3");
    sources[1].emit("ready", { checkpoint: "v1;reports=3" });
    run(50_000);
    expect(manager.getStatus()).toBe("reconnecting");
    expect(sources[1].closed).toBe(true);
  });

  it("replaces a connection that never sends its first message", () => {
    const { manager, sources, run } = harness();
    manager.subscribe("reports", null, listener());
    run(0);
    run(50_000);
    expect(sources[0].closed).toBe(true);
    expect(manager.getStatus()).toBe("reconnecting");
    run(1000);
    expect(sources).toHaveLength(2);
  });

  it("rechecks a stale live connection on resume and coalesces duplicate signals", () => {
    const { manager, sources, run, advanceClock } = harness();
    let resumes = 0;
    manager.subscribe("reports", null, { ...listener(), onResume: () => { resumes++; } });
    run(0);
    sources[0].emit("ready", { checkpoint: "v1;reports=3" });
    manager.resume();
    expect(sources).toHaveLength(1);
    advanceClock(60_000);
    manager.resume();
    manager.resume();
    expect(sources[0].closed).toBe(true);
    expect(sources).toHaveLength(2);
    expect(resumes).toBe(1);
    expect(decodeURIComponent(sources[1].url)).toContain("checkpoint=v1;reports=3");
  });

  it("opens nothing when live updates are disabled", () => {
    const { manager, sources, run } = harness(false);
    manager.subscribe("reports", null, listener());
    run();
    expect(sources).toHaveLength(0);
    expect(manager.getStatus()).toBe("disabled");
  });

  it("reads one scope's offset from a checkpoint", () => {
    expect(checkpointOffset("v1;admin:sync=3;reports=9", "reports")).toBe(9);
    expect(checkpointOffset("v1;reports=9", "admin:sync")).toBeNull();
    expect(checkpointOffset(null, "reports")).toBeNull();
  });
});
