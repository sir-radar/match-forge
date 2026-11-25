import { parseCheckpoint, parseProductEvent, type ProductEvent } from "@/lib/contracts";

// One committed-event connection per tab (product-event-v1). Consumers register
// scopes; the manager owns the single EventSource, resume checkpoints,
// de-duplication, reconnection and connection state. It never polls: a lost
// stream reconnects with bounded backoff, and a gap it cannot replay is
// reported as a reset so the consumer reloads one snapshot.

export type LiveStatus = "idle" | "connecting" | "live" | "reconnecting" | "offline" | "disabled";

export type LiveListener = {
  onChange: (event: ProductEvent) => void;
  /** Replay is impossible for this scope; reload one snapshot. */
  onReset: () => void;
  onResume?: () => void;
};

type EventSourceLike = Pick<EventSource, "addEventListener" | "close" | "readyState">;
type Environment = {
  createSource: (url: string) => EventSourceLike;
  setTimer: (callback: () => void, delay: number) => unknown;
  clearTimer: (timer: unknown) => void;
  random: () => number;
  now: () => number;
  enabled: boolean;
};

const CONNECT_TIMEOUT = 10_000;
const STALL_AFTER = 50_000;
const RESUME_AFTER = 25_000;
const RESUME_COALESCE = 1_000;
const MAX_BACKOFF = 30_000;
const SEEN_LIMIT = 2_000;

type ScopeState = { listeners: Set<LiveListener>; cursor: number | null };

export function checkpointOffset(checkpoint: string | null | undefined, scope: string): number | null {
  if (!checkpoint) return null;
  for (const part of checkpoint.split(";").slice(1)) {
    const [name, offset] = part.split("=");
    if (name === scope && /^[0-9]{1,18}$/.test(offset ?? "")) return Number(offset);
  }
  return null;
}

export class LiveEventManager {
  private readonly scopes = new Map<string, ScopeState>();
  private readonly statusListeners = new Set<() => void>();
  private readonly seen = new Set<string>();
  private source: EventSourceLike | null = null;
  private connectedKey = "";
  private status: LiveStatus;
  private failures = 0;
  private reconnectTimer: unknown = null;
  private stallTimer: unknown = null;
  private scheduled = false;
  private lastFrameAt = -Infinity;
  private lastResumeAt = -Infinity;

  constructor(private readonly environment: Environment) {
    this.status = environment.enabled ? "idle" : "disabled";
  }

  getStatus = () => this.status;

  subscribeStatus = (listener: () => void) => {
    this.statusListeners.add(listener);
    return () => { this.statusListeners.delete(listener); };
  };

  /** Registers a scope consumer. The first checkpoint for a scope sets where replay starts. */
  subscribe(scope: string, checkpoint: string | null, listener: LiveListener): () => void {
    const state = this.scopes.get(scope) ?? { listeners: new Set(), cursor: null };
    state.cursor ??= checkpointOffset(checkpoint, scope);
    state.listeners.add(listener);
    this.scopes.set(scope, state);
    this.scheduleConnect();
    return () => {
      state.listeners.delete(listener);
      if (state.listeners.size === 0 && this.scopes.get(scope) === state) {
        this.scopes.delete(scope);
        this.scheduleConnect();
      }
    };
  }

  /** Revalidate after interruption, even when the previous connection reported live. */
  resume = (force = false) => {
    if (this.scopes.size === 0) return;
    const now = this.environment.now();
    if (now - this.lastResumeAt < RESUME_COALESCE) return;
    if (!force && this.source && now - this.lastFrameAt < RESUME_AFTER) return;
    this.lastResumeAt = now;
    for (const state of this.scopes.values()) state.listeners.forEach((listener) => listener.onResume?.());
    if (this.environment.enabled) {
      this.failures = 0;
      this.connect(true);
    }
  };

  offline = () => {
    if (!this.environment.enabled) return;
    this.closeSource();
    this.clearReconnect();
    this.setStatus("offline");
  };

  private scheduleConnect() {
    if (this.scheduled || !this.environment.enabled) return;
    this.scheduled = true;
    // Coalesces registrations made in the same render.
    this.environment.setTimer(() => { this.scheduled = false; this.connect(false); }, 0);
  }

  private key() {
    return [...this.scopes.keys()].sort().join(",");
  }

  private connect(force: boolean) {
    const key = this.key();
    if (!force && key === this.connectedKey && this.source) return;
    this.closeSource();
    this.clearReconnect();
    this.connectedKey = key;
    if (!key) {
      this.setStatus("idle");
      return;
    }
    if (this.status === "offline" && !force) return;
    const offsets = [...this.scopes.entries()].filter(([, state]) => state.cursor !== null).sort(([left], [right]) => left.localeCompare(right));
    const checkpoint = offsets.length ? `&checkpoint=${encodeURIComponent(`v1;${offsets.map(([scope, state]) => `${scope}=${state.cursor}`).join(";")}`)}` : "";
    const source = this.environment.createSource(`/api/events?scopes=${encodeURIComponent(key)}${checkpoint}`);
    this.source = source;
    this.armTimeout(CONNECT_TIMEOUT);
    this.setStatus(this.failures ? "reconnecting" : "connecting");
    const current = (handler: (data: string) => void) => (message: Event) => {
      if (this.source !== source) return;
      handler((message as MessageEvent<string>).data);
    };
    source.addEventListener("ready", current((data) => this.ready(data)));
    source.addEventListener("change", current((data) => this.change(data)));
    source.addEventListener("reset", current((data) => this.reset(data)));
    source.addEventListener("heartbeat", current((data) => this.heartbeat(data)));
    source.addEventListener("error", () => { if (this.source === source) this.retry(); });
  }

  private ready(data: string) {
    const checkpoint = readCheckpoint(data);
    if (!checkpoint) return;
    this.touch();
    this.failures = 0;
    this.setStatus("live");
    for (const [scope, state] of this.scopes) state.cursor ??= checkpointOffset(checkpoint, scope);
  }

  private heartbeat(data: string) {
    try {
      const { at, checkpoint } = JSON.parse(data);
      if (typeof at === "string" && Number.isFinite(Date.parse(at)) && parseCheckpoint(checkpoint)) this.touch();
    } catch {
      // Malformed frames do not extend the connection deadline.
    }
  }

  private change(data: string) {
    let event: ProductEvent;
    try {
      event = parseProductEvent(JSON.parse(data));
    } catch {
      // An incompatible event cannot be applied; every subscribed scope reloads once.
      for (const state of this.scopes.values()) state.listeners.forEach((listener) => listener.onReset());
      return;
    }
    const state = this.scopes.get(event.scope);
    if (state) this.touch();
    if (!state || this.seen.has(event.change_id) || (state.cursor !== null && event.offset <= state.cursor)) return;
    this.remember(event.change_id);
    const gap = state.cursor !== null && event.offset > state.cursor + 1;
    state.cursor = event.offset;
    if (gap) state.listeners.forEach((listener) => listener.onReset());
    state.listeners.forEach((listener) => listener.onChange(event));
  }

  private reset(data: string) {
    let scope = "";
    try { scope = String(JSON.parse(data).scope ?? ""); } catch { return; }
    const state = this.scopes.get(scope);
    if (!state) return;
    const offset = checkpointOffset(readCheckpoint(data), scope);
    if (offset === null) return;
    this.touch();
    state.cursor = offset;
    state.listeners.forEach((listener) => listener.onReset());
  }

  private remember(id: string) {
    this.seen.add(id);
    if (this.seen.size > SEEN_LIMIT) this.seen.delete(this.seen.values().next().value!);
  }

  // A stream that stops sending heartbeats is treated as lost.
  private touch() {
    this.lastFrameAt = this.environment.now();
    this.armTimeout(STALL_AFTER);
  }

  private armTimeout(delay: number) {
    if (this.stallTimer !== null) this.environment.clearTimer(this.stallTimer);
    this.stallTimer = this.environment.setTimer(() => { this.stallTimer = null; this.retry(); }, delay);
  }

  private retry() {
    this.closeSource();
    if (this.status === "offline") return;
    this.failures++;
    this.setStatus("reconnecting");
    // Exponential backoff with full jitter avoids a reconnection storm after a restart.
    const ceiling = Math.min(MAX_BACKOFF, 1000 * 2 ** Math.min(this.failures - 1, 5));
    const delay = Math.round(ceiling / 2 + this.environment.random() * ceiling / 2);
    this.clearReconnect();
    this.reconnectTimer = this.environment.setTimer(() => { this.reconnectTimer = null; this.connect(true); }, delay);
  }

  private closeSource() {
    this.source?.close();
    this.source = null;
    if (this.stallTimer !== null) this.environment.clearTimer(this.stallTimer);
    this.stallTimer = null;
  }

  private clearReconnect() {
    if (this.reconnectTimer !== null) this.environment.clearTimer(this.reconnectTimer);
    this.reconnectTimer = null;
  }

  private setStatus(status: LiveStatus) {
    if (this.status === status) return;
    this.status = status;
    this.statusListeners.forEach((listener) => listener());
  }
}

function readCheckpoint(data: string): string | null {
  try {
    return parseCheckpoint(JSON.parse(data).checkpoint);
  } catch {
    return null;
  }
}

let shared: LiveEventManager | null = null;

/** The tab's single manager. Rollback: NEXT_PUBLIC_MATCHFORGE_LIVE_EVENTS=off. */
export function liveEvents(): LiveEventManager {
  if (shared) return shared;
  shared = new LiveEventManager({
    createSource: (url) => new EventSource(url),
    setTimer: (callback, delay) => window.setTimeout(callback, delay),
    clearTimer: (timer) => window.clearTimeout(timer as number),
    random: Math.random,
    now: Date.now,
    enabled: process.env.NEXT_PUBLIC_MATCHFORGE_LIVE_EVENTS !== "off" && typeof EventSource !== "undefined",
  });
  const manager = shared;
  const resume = (force = false) => { if (!document.hidden && navigator.onLine) manager.resume(force); };
  window.addEventListener("online", () => resume(true));
  window.addEventListener("offline", manager.offline);
  window.addEventListener("focus", () => resume());
  window.addEventListener("pageshow", (event) => resume(event.persisted));
  document.addEventListener("resume", () => resume(true));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) resume(); });
  return manager;
}
