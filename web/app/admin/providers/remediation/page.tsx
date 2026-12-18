import { ProviderRemediationPanel } from "@/components/providers/provider-worklists";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import type { ProviderRemediationItem } from "@/lib/provider-integrity";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Remediation · MatchForge" };

export default async function Page() {
  const result = await adminGet("/v1/admin/provider-remediation", (v) => v as { cases: ProviderRemediationItem[] });
  if (!result.ok) {
    return (
      <div className="page">
        <SectionFailure failure={result.error} what="Provider Remediation" />
      </div>
    );
  }
  return <ProviderRemediationPanel cases={result.data.cases ?? []} />;
}
