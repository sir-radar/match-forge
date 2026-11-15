"use client";

import { useCallback, useSyncExternalStore } from "react";
import { readRivalryFilter, storeRivalryFilter, type RivalryFilter } from "@/lib/rivalry-filter";

const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => { listeners.delete(listener); window.removeEventListener("storage", listener); };
}

/** Persisted across visits and tabs. The server renders every fixture; the stored choice applies after hydration. */
export function useRivalryFilter(): [RivalryFilter, (value: RivalryFilter) => void] {
  const value = useSyncExternalStore(subscribe, readRivalryFilter, () => "" as RivalryFilter);
  const update = useCallback((next: RivalryFilter) => {
    storeRivalryFilter(next);
    listeners.forEach((listener) => listener());
  }, []);
  return [value, update];
}
