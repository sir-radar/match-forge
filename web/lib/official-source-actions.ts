import { SourceActionError, type ActionResult } from "@/components/external-sources/owner-actions";
import type { OfficialChange, OfficialSourceState } from "@/lib/official-sources";

// Browser calls go through the same-origin Admin bridge. A 403 means the owner
// session is locked, so the shared ActionButton asks for the credential once.
export async function postOfficial(path: string, body: object): Promise<ActionResult & { plan?: OfficialPlan }> {
  const response = await fetch(`/admin/api/official-sources/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok && !(response.status === 409 && result.plan)) {
    throw new SourceActionError(
      typeof result.error === "string" ? result.error : "The request failed. Try again.",
      response.status === 403 ? "owner_locked" : typeof result.code === "string" ? result.code : undefined,
      typeof result.active_run?.run_id === "string" ? result.active_run.run_id : undefined,
    );
  }
  const run = typeof result.run?.run_id === "string" ? result.run.run_id : undefined;
  return { ...result, run_id: run, status: typeof result.status === "string" ? result.status : result.run?.status };
}

export type OfficialDuplicate = { kind: string; publisher_code: string; scope_code?: string; message: string; blocking: boolean };
export type OfficialPlan = {
  publisher_action: "CREATE" | "EXTEND"; publisher_code: string; scope_code: string; canonical_domain: string;
  duplicates: OfficialDuplicate[]; accepted: boolean;
};

export function scopePath(publisher: string, scope: string, endpoint: "actions" | "edit" = "actions"): string {
  return `${encodeURIComponent(publisher)}/${encodeURIComponent(scope)}/${endpoint}`;
}

export type OfficialIssue = { kind: string; severity: "BLOCKING" | "WARNING"; field?: string; message: string };
export type OfficialEditPlan = {
  accepted: boolean; revision: number; next_revision: number; changes: OfficialChange[]; issues: OfficialIssue[];
  impact: { status_before: string; status_after: string; operation: string; adapter_reset: boolean; schedule: string;
    snapshots_retained: number; result_decisions_retained: number; publisher_scopes_affected: number; summary: string };
  state: OfficialSourceState; rollback_to?: number;
};

// Preview never writes and needs no owner session; a stale revision or a
// running job comes back as an error with a code the editor explains.
export async function postEdit(publisher: string, scope: string, body: object): Promise<ActionResult & { plan?: OfficialEditPlan; run_error?: string }> {
  const response = await fetch(`/admin/api/official-sources/${scopePath(publisher, scope, "edit")}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok && !(response.status === 409 && result.plan)) {
    throw new SourceActionError(
      typeof result.error === "string" ? result.error : "The request failed. Try again.",
      response.status === 403 ? "owner_locked" : typeof result.code === "string" ? result.code : undefined,
      typeof result.active_run?.run_id === "string" ? result.active_run.run_id : undefined,
    );
  }
  const run = typeof result.run?.run_id === "string" ? result.run.run_id : undefined;
  return { ...result, run_id: run, status: typeof result.status === "string" ? result.status : undefined };
}
