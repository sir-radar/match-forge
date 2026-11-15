import type { FixtureRivalry } from "@/lib/contracts";

/** "" shows every fixture; the API accepts the same values as `rivalry=`. */
export type RivalryFilter = "" | "exclude" | "only";

export const RIVALRY_FILTER_OPTIONS: readonly { value: RivalryFilter; label: string }[] = [
  { value: "", label: "All fixtures" },
  { value: "exclude", label: "Hide derbies & rivalries" },
  { value: "only", label: "Only rivalries" },
];

const STORAGE_KEY = "matchforge.rivalry-filter";

export function matchesRivalryFilter(rivalry: FixtureRivalry | null, filter: RivalryFilter): boolean {
  if (filter === "exclude") return rivalry === null;
  if (filter === "only") return rivalry !== null;
  return true;
}

export function parseRivalryFilter(value: string | null): RivalryFilter {
  return value === "exclude" || value === "only" ? value : "";
}

// Used when storage is blocked (private windows, disabled site data): the choice then lasts for this page view.
let pageValue: RivalryFilter = "";

/** The viewer's remembered choice. A convenience only; nothing else depends on it. */
export function readRivalryFilter(): RivalryFilter {
  try { return parseRivalryFilter(window.localStorage.getItem(STORAGE_KEY)); } catch { return pageValue; }
}

export function storeRivalryFilter(value: RivalryFilter): void {
  pageValue = value;
  try {
    if (value) window.localStorage.setItem(STORAGE_KEY, value);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch { /* kept for this page view only */ }
}
