import { ProviderConflictsPanel } from "@/components/providers/provider-worklists";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import type { ProviderConflictItem } from "@/lib/provider-integrity";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Conflicts · MatchForge" };

export default async function Page() {
  const result = await adminGet("/v1/admin/provider-conflicts", (v) => v as { conflicts: ProviderConflictItem[] });
  if (!result.ok) {
    return (
      <div className="page">
        <SectionFailure failure={result.error} what="Provider Conflicts" />
      </div>
    );
  }
  return <ProviderConflictsPanel conflicts={result.data.conflicts ?? []} />;
}
