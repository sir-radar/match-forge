"use client";

import { useEffect, useSyncExternalStore } from "react";

const STORAGE_KEY = "mf-dismissed-operation-feedback-v1";
const CHANGE_EVENT = "mf:operation-feedback-dismissed";
const MAX_ENTRIES = 200;
const TTL_MS = 7 * 24 * 60 * 60_000;

type DismissedMap = Record<string, number>;

let cachedRaw: string | null = null;
let cachedMap: DismissedMap = {};
let memoryFallback: DismissedMap = {};

function hasLocalStorage(): boolean {
  try {
    return typeof window !== "undefined" && typeof window.localStorage?.getItem === "function";
  } catch {
    return false;
  }
}

function prune(entries: DismissedMap, now: number): DismissedMap {
  const cutoff = now - TTL_MS;
  const fresh = Object.entries(entries)
    .filter(([, ts]) => typeof ts === "number" && Number.isFinite(ts) && ts >= cutoff)
    .sort((a, b) => b[1] - a[1])
    .slice(0, MAX_ENTRIES);
  return Object.fromEntries(fresh);
}

function readMap(): DismissedMap {
  if (typeof window === "undefined") return {};
  if (!hasLocalStorage()) {
    memoryFallback = prune(memoryFallback, Date.now());
    return memoryFallback;
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY) ?? "";
    if (raw === cachedRaw) return cachedMap;
    cachedRaw = raw;
    if (!raw) {
      cachedMap = {};
      return cachedMap;
    }
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) {
      cachedMap = {};
      return cachedMap;
    }
    cachedMap = prune(parsed as DismissedMap, Date.now());
    return cachedMap;
  } catch {
    return memoryFallback;
  }
}

function writeMap(next: DismissedMap): void {
  if (typeof window === "undefined") return;
  const pruned = prune(next, Date.now());
  memoryFallback = pruned;
  const raw = JSON.stringify(pruned);
  cachedRaw = raw;
  cachedMap = pruned;
  if (hasLocalStorage()) {
    try {
      window.localStorage.setItem(STORAGE_KEY, raw);
    } catch {
      /* Storage quota or privacy mode is optional. */
    }
  }
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

export function subscribeDismissals(onChange: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  const handleStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === STORAGE_KEY) onChange();
  };
  window.addEventListener("storage", handleStorage);
  window.addEventListener(CHANGE_EVENT, onChange);
  return () => {
    window.removeEventListener("storage", handleStorage);
    window.removeEventListener(CHANGE_EVENT, onChange);
  };
}

export function isFeedbackDismissed(operationKey: string | null | undefined): boolean {
  if (!operationKey) return false;
  return Boolean(readMap()[operationKey]);
}

export function dismissFeedback(operationKey: string): void {
  if (!operationKey) return;
  const current = readMap();
  if (current[operationKey]) return;
  writeMap({ ...current, [operationKey]: Date.now() });
}

export function dismissAllFeedback(operationKeys: readonly string[]): void {
  const valid = operationKeys.filter(Boolean);
  if (!valid.length) return;
  const current = readMap();
  const now = Date.now();
  let changed = false;
  const next = { ...current };
  for (const key of valid) {
    if (!next[key]) {
      next[key] = now;
      changed = true;
    }
  }
  if (changed) writeMap(next);
}

/** Tracks whether an operation notification is dismissed, with optional auto-expiry for clean completions. */
export function useOperationDismissed(
  operationKey: string | null | undefined,
  autoExpireMs?: number,
): boolean {
  const dismissed = useSyncExternalStore(
    subscribeDismissals,
    () => isFeedbackDismissed(operationKey),
    () => false,
  );

  useEffect(() => {
    if (!operationKey || dismissed || !autoExpireMs || autoExpireMs <= 0) return;
    const timer = window.setTimeout(() => {
      dismissFeedback(operationKey);
    }, autoExpireMs);
    return () => window.clearTimeout(timer);
  }, [operationKey, dismissed, autoExpireMs]);

  return dismissed;
}

export function useVisibleFeedbackKeys(keys: readonly string[]): string[] {
  return useSyncExternalStore(
    subscribeDismissals,
    () => {
      const map = readMap();
      return keys.filter((key) => Boolean(key) && !map[key]).join("\n");
    },
    () => "",
  )
    .split("\n")
    .filter(Boolean);
}
