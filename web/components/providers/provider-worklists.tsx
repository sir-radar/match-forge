"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { EmptyMessage } from "@/components/resolution/section-state";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import {
  postProviderIntegrity,
  type ProviderConflictItem,
  type ProviderIncidentItem,
  type ProviderRemediationItem,
} from "@/lib/provider-integrity";

export function ProviderConflictsPanel({ conflicts }: { conflicts: ProviderConflictItem[] }) {
  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Conflicts &amp; Findings</h1>
          <p className="mf-muted text-sm">Open integrity findings, duplicate fixture conflicts, and identity mismatches across providers.</p>
        </div>
      </header>
      <ProviderSubnav />
      {conflicts.length === 0 ? (
        <EmptyMessage title="No open conflicts" detail="No open provider integrity findings require review." />
      ) : (
        <div className="overflow-x-auto rounded-sm border">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b bg-[var(--high)]">
                <th className="px-3 py-2">Provider</th>
                <th className="px-3 py-2">Category</th>
                <th className="px-3 py-2">Severity</th>
                <th className="px-3 py-2">Subject</th>
                <th className="px-3 py-2">Summary</th>
                <th className="px-3 py-2">Created</th>
              </tr>
            </thead>
            <tbody>
              {conflicts.map((item) => (
                <tr key={item.finding_id} className="border-b last:border-b-0">
                  <td className="px-3 py-2 font-mono">
                    <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.provider_code)}`}>{item.provider_code}</Link>
                  </td>
                  <td className="px-3 py-2 font-mono">{item.category}</td>
                  <td className="px-3 py-2">{item.severity}</td>
                  <td className="px-3 py-2 font-mono">{item.subject_kind}:{item.subject_id}</td>
                  <td className="px-3 py-2">{item.summary}</td>
                  <td className="px-3 py-2">{item.created_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function ProviderIncidentsPanel({
  incidents,
  initialOwnerExpiry,
}: {
  incidents: ProviderIncidentItem[];
  initialOwnerExpiry: string | null;
}) {
  const router = useRouter();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function resolveIncident(id: string) {
    setBusyId(id);
    setError(null);
    try {
      await postProviderIntegrity(`provider-incidents/${encodeURIComponent(id)}/actions`, {
        kind: "RESOLVE",
        reason: "Resolved via Provider Integrity Admin",
      });
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to resolve incident");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <OwnerSessionProvider initialExpiry={initialOwnerExpiry}>
      <div className="page sync-admin">
        <header className="page-heading">
          <div>
            <h1>Provider Integrity Incidents</h1>
            <p className="mf-muted text-sm">Detected provider integrity incidents, containment status, and owner-approved resolution.</p>
          </div>
        </header>
        <ProviderSubnav />
        <OwnerSessionStatus />
        {error ? <p role="alert" className="my-2 text-xs text-red-600">{error}</p> : null}
        {incidents.length === 0 ? (
          <EmptyMessage title="No incidents recorded" detail="No provider integrity incidents have been detected." />
        ) : (
          <div className="mt-3 overflow-x-auto rounded-sm border">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b bg-[var(--high)]">
                  <th className="px-3 py-2">Provider</th>
                  <th className="px-3 py-2">Category</th>
                  <th className="px-3 py-2">Severity</th>
                  <th className="px-3 py-2">State</th>
                  <th className="px-3 py-2">Summary</th>
                  <th className="px-3 py-2">Action</th>
                </tr>
              </thead>
              <tbody>
                {incidents.map((item) => (
                  <tr key={item.incident_id} className="border-b last:border-b-0">
                    <td className="px-3 py-2 font-mono">
                      <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.provider_code)}`}>{item.provider_code}</Link>
                    </td>
                    <td className="px-3 py-2 font-mono">{item.category}</td>
                    <td className="px-3 py-2">{item.severity}</td>
                    <td className="px-3 py-2 font-mono">{item.current_state}</td>
                    <td className="px-3 py-2">{item.summary}</td>
                    <td className="px-3 py-2">
                      {item.current_state !== "RESOLVED" ? (
                        <button
                          type="button"
                          disabled={busyId === item.incident_id}
                          onClick={() => void resolveIncident(item.incident_id)}
                          className="rounded-sm border px-2 py-1 text-[11px] disabled:opacity-50"
                        >
                          Resolve
                        </button>
                      ) : (
                        <span className="mf-muted">Resolved</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </OwnerSessionProvider>
  );
}

export function ProviderRemediationPanel({ cases }: { cases: ProviderRemediationItem[] }) {
  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Remediation Cases</h1>
          <p className="mf-muted text-sm">Governed remediation cases and deletion tracking across providers.</p>
        </div>
      </header>
      <ProviderSubnav />
      {cases.length === 0 ? (
        <EmptyMessage title="No remediation cases" detail="No governed remediation cases have been opened." />
      ) : (
        <div className="overflow-x-auto rounded-sm border">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b bg-[var(--high)]">
                <th className="px-3 py-2">Provider</th>
                <th className="px-3 py-2">Action</th>
                <th className="px-3 py-2">Status</th>
                <th className="px-3 py-2">Reason</th>
                <th className="px-3 py-2">Created</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((item) => (
                <tr key={item.case_id} className="border-b last:border-b-0">
                  <td className="px-3 py-2 font-mono">
                    <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.provider_code)}`}>{item.provider_code}</Link>
                  </td>
                  <td className="px-3 py-2 font-mono">{item.action_kind}</td>
                  <td className="px-3 py-2">{item.status}</td>
                  <td className="px-3 py-2">{item.reason}</td>
                  <td className="px-3 py-2">{item.created_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
