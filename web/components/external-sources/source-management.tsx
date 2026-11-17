import { ManageExternalSource } from "@/components/external-sources/manage-source";
import { SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";

export type SourceReview = {
  review_id: string;
  status: string;
  operation: string;
  prediction_date: string | null;
  configuration_version: number | null;
  evidence: Record<string, unknown>;
};

export type ManagedSourceData = {
  code: string;
  name: string;
  url: string;
  engine: string;
  lifecycle: string;
  rights_review: string | null;
  candidate_version: number | null;
  approved_version: number | null;
  activation_ready: boolean;
  configuration: Record<string, unknown> | null;
  schedule_hour: number | null;
  versions: { version: number; origin: string; created_at: string }[];
  reviews: SourceReview[];
  events: { event_id: string; action: string; reason: string; recorded_at: string; configuration_version: number | null }[];
  // Totals behind the recent windows above (latest 30 revisions, 10 checks, 30 actions).
  version_count?: number;
  review_count?: number;
  event_count?: number;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function response(value: unknown): ManagedSourceData {
  if (!isRecord(value) || typeof value.name !== "string" || typeof value.code !== "string" ||
      typeof value.url !== "string" || typeof value.lifecycle !== "string" ||
      typeof value.engine !== "string" || typeof value.activation_ready !== "boolean" || !Array.isArray(value.versions) ||
      !Array.isArray(value.reviews) || !Array.isArray(value.events) ||
      (value.configuration !== null && !isRecord(value.configuration))) {
    throw new ContractError("Invalid source management record");
  }
  return value as ManagedSourceData;
}

export async function ManagedSource({ code, day, run }: { code: string; day: string; run?: string }) {
  const result = await adminGet(`/v1/admin/external-sources/${encodeURIComponent(code)}/management`, response);
  if (!result.ok) return <SectionFailure what="Source management" failure={result.error} />;
  return <ManageExternalSource key={`${code}:${result.data.candidate_version}`} source={result.data} day={day} initialRun={run} />;
}
