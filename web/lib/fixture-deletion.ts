// Governed deletion manifests (#883). Under the owner's standing, revocable
// authorization (AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1) a manifest is READY
// and runs automatically; without it the owner confirms the exact manifest_sha256.
// FAILED is the only escalation: a check failed and the owner investigates.

export type DeletionManifest = {
  manifest_sha256: string;
  status: "READY" | "AWAITING_OWNER" | "EXECUTING" | "EXECUTED" | "SUPERSEDED" | "FAILED";
  fixtures: number;
  tables: Record<string, number>;
  retained_records: number;
  retained_reasons: Record<string, number>;
  backup_id: string;
  rehearsal: { counts_match_manifest: boolean; rolled_back: boolean; duration_ms: number };
  prepared_at: string;
  confirmed: boolean;
  deleted: number | null;
  error: string | null;
};

const object = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
const counts = (value: unknown): Record<string, number> =>
  Object.fromEntries(Object.entries(object(value)).filter((entry): entry is [string, number] => typeof entry[1] === "number"));
const STATUSES = new Set(["READY", "AWAITING_OWNER", "EXECUTING", "EXECUTED", "SUPERSEDED", "FAILED"]);

export function parseDeletionManifests(value: unknown): DeletionManifest[] {
  const items = object(value).items;
  if (!Array.isArray(items)) throw new Error("Invalid deletion manifests response");
  return items.map((raw) => {
    const item = object(raw);
    const summary = object(item.summary);
    const rehearsal = object(item.rehearsal);
    const sha = item.manifest_sha256;
    if (typeof sha !== "string" || !/^[0-9a-f]{64}$/.test(sha) || !STATUSES.has(String(item.status))) throw new Error("Invalid deletion manifest");
    const execution = object(item.execution);
    return {
      manifest_sha256: sha,
      status: item.status as DeletionManifest["status"],
      fixtures: typeof summary.fixtures === "number" ? summary.fixtures : 0,
      tables: counts(summary.tables),
      retained_records: typeof summary.retained_records === "number" ? summary.retained_records : 0,
      retained_reasons: counts(summary.retained_reasons),
      backup_id: typeof item.backup_id === "string" ? item.backup_id : "",
      rehearsal: {
        counts_match_manifest: rehearsal.counts_match_manifest === true,
        rolled_back: rehearsal.rolled_back === true,
        duration_ms: typeof rehearsal.duration_ms === "number" ? rehearsal.duration_ms : 0,
      },
      prepared_at: typeof item.prepared_at === "string" ? item.prepared_at : "",
      confirmed: item.confirmed === true,
      deleted: typeof execution.deleted === "number" ? execution.deleted : null,
      error: typeof execution.error === "string" ? execution.error : null,
    };
  });
}

// What the owner was shown, recorded with the confirmation (record_owner_confirmation
// requires tables, backup_id and rehearsal).
export function confirmationRequest(manifest: DeletionManifest) {
  return {
    subject_kind: "DELETION_MANIFEST",
    subject: { manifest_sha256: manifest.manifest_sha256 },
    shown: { tables: manifest.tables, fixtures: manifest.fixtures, backup_id: manifest.backup_id, rehearsal: manifest.rehearsal },
  };
}

export class DeletionConfirmationError extends Error {
  constructor(message: string, readonly code?: string) {
    super(message);
  }
}

export async function loadDeletionManifests(signal?: AbortSignal): Promise<DeletionManifest[]> {
  const response = await fetch("/admin/api/resolution/deletions", { cache: "no-store", signal });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw new DeletionConfirmationError("Deletion manifests could not be loaded.");
  return parseDeletionManifests(body);
}

export async function confirmDeletionManifest(manifest: DeletionManifest): Promise<void> {
  const response = await fetch("/admin/api/owner-confirmations", {
    method: "POST", cache: "no-store", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(confirmationRequest(manifest)),
  });
  if (response.ok) return;
  const body = object(await response.json().catch(() => null));
  throw new DeletionConfirmationError(typeof body.error === "string" ? body.error : "The confirmation was not recorded.", typeof body.code === "string" ? body.code : undefined);
}
