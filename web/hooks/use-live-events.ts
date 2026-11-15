"use client";

import { useEffect, useRef, useSyncExternalStore } from "react";
import type { ProductEvent } from "@/lib/contracts";
import { liveEvents, type LiveStatus } from "@/lib/live-events";

type Handlers = { onChange: (event: ProductEvent) => void; onReset: () => void };

/**
 * Subscribes to one committed-event scope from a snapshot checkpoint. A null
 * scope subscribes to nothing. Handlers may change every render.
 */
export function useLiveScope(scope: string | null, checkpoint: string | null, handlers: Handlers) {
  const latest = useRef(handlers);
  useEffect(() => { latest.current = handlers; });
  useEffect(() => {
    if (!scope) return;
    return liveEvents().subscribe(scope, checkpoint, {
      onChange: (event) => latest.current.onChange(event),
      onReset: () => latest.current.onReset(),
    });
  }, [scope, checkpoint]);
}

const serverStatus = (): LiveStatus => "idle";

export function useLiveStatus(): LiveStatus {
  return useSyncExternalStore(
    (listener) => liveEvents().subscribeStatus(listener),
    () => liveEvents().getStatus(),
    serverStatus,
  );
}
