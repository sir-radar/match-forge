"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { ProductEvent } from "@/lib/contracts";
import { liveEvents, type LiveStatus } from "@/lib/live-events";

type Handlers = { onChange: (event: ProductEvent) => void; onReset: () => void };

/**
 * Subscribes to one committed-event scope. It waits for the first snapshot
 * checkpoint (null) and keeps it, so later refetches of the same scope do not
 * reconnect; "" joins at the current head. A null scope subscribes to nothing.
 * Handlers may change every render.
 */
export function useLiveScope(scope: string | null, checkpoint: string | null, handlers: Handlers) {
  const [start, setStart] = useState({ scope, checkpoint });
  let current = start;
  if (start.scope !== scope || (start.checkpoint === null && checkpoint !== null)) {
    current = { scope, checkpoint };
    setStart(current);
  }
  const latest = useRef(handlers);
  useEffect(() => { latest.current = handlers; });
  useEffect(() => {
    if (!current.scope || current.checkpoint === null) return;
    return liveEvents().subscribe(current.scope, current.checkpoint || null, {
      onChange: (event) => latest.current.onChange(event),
      onReset: () => latest.current.onReset(),
    });
  }, [current.scope, current.checkpoint]);
}

/** Collapses a burst of changes into one reload after delay milliseconds. */
export function useCoalesced(action: () => void, delay: number): () => void {
  const timer = useRef<number | null>(null);
  const latest = useRef(action);
  useEffect(() => { latest.current = action; });
  useEffect(() => () => { if (timer.current !== null) window.clearTimeout(timer.current); }, []);
  return useCallback(() => {
    timer.current ??= window.setTimeout(() => { timer.current = null; latest.current(); }, delay);
  }, [delay]);
}

const serverStatus = (): LiveStatus => "idle";

export function useLiveStatus(): LiveStatus {
  return useSyncExternalStore(
    (listener) => liveEvents().subscribeStatus(listener),
    () => liveEvents().getStatus(),
    serverStatus,
  );
}
