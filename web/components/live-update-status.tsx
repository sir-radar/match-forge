"use client";

import { useLiveStatus } from "@/hooks/use-live-events";

// Delivery state only. A connected stream says nothing about whether a score
// is verified or current; fixtures carry their own freshness.
const TEXT = {
  off: "Live updates off · showing loaded information",
  idle: "Connecting to live updates…",
  connecting: "Connecting to live updates…",
  live: "Live updates connected",
  reconnecting: "Reconnecting · showing last verified information",
  offline: "Offline · showing last verified information",
} as const;

export function LiveUpdateStatus({ available, onRefresh }: { available: boolean; onRefresh: () => void }) {
  const status = useLiveStatus();
  const state = !available || status === "disabled" ? "off" : status;
  const manual = state === "off" || state === "reconnecting" || state === "offline";
  return <span className="live-update-status" data-state={state} role="status" aria-live="polite">
    <i aria-hidden="true" />{TEXT[state]}
    {manual && <button type="button" onClick={onRefresh}>Refresh</button>}
  </span>;
}
