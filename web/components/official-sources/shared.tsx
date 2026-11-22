import { ContractError } from "@/lib/admin-errors";

// Shared by the registry list and the source workspace.
export const OFFICIAL_PATH = "/admin/data-sync/official-sources";

// tab, edit and prefill belong to the open source; they are shareable deep links.
export type OfficialQuery = { status: string; q: string; page: string; open: string; outcome?: string; tab?: string; edit?: string; prefill?: string; prefill_role?: string };
export const WORKSPACE_TABS = [["overview", "Overview"], ["configuration", "Configuration"], ["extraction", "Extraction"],
  ["acquisition", "Acquisition"], ["history", "Evidence & history"]] as const;

export const time = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

export function when(value: string | null) {
  return value ? <time dateTime={value}>{time.format(new Date(value))} UTC</time> : <>—</>;
}

export function strict<T>(parse: (value: unknown) => T) {
  return (value: unknown) => {
    try { return parse(value); }
    catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid official sources response"); }
  };
}

export function href(query: OfficialQuery, change: Partial<OfficialQuery>) {
  // Workspace state never leaks into list navigation unless asked for.
  const merged = { ...query, tab: "", edit: "", prefill: "", prefill_role: "", ...change };
  return `${OFFICIAL_PATH}?${new URLSearchParams(Object.entries(merged).filter(([, value]) => value))}`;
}
