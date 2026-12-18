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
  type ProviderDeletionManifest,
  type ProviderIncidentItem,
  type ProviderRemediationEvent,
} from "@/lib/provider-integrity";

export function ProviderConflictsPanel({ conflicts }: { conflicts: ProviderConflictItem[] }) {
  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Conflicts &amp; Disputes</h1>
          <p className="mf-muted text-sm">Fixtures with disagreeing final scores across independent providers.</p>
        </div>
      </header>
      <ProviderSubnav />
      {conflicts.length === 0 ? (
        <EmptyMessage title="No open conflicts" detail="No disagreeing provider results require review." />
      ) : (
        <div className="overflow-x-auto rounded-sm border">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b bg-[var(--high)]">
                <th className="px-3 py-2">Fixture ID</th>
                <th className="px-3 py-2">Canonical Score</th>
                <th className="px-3 py-2">Disagreeing Finals</th>
              </tr>
            </thead>
            <tbody>
              {conflicts.map((item) => (
                <tr key={item.fixture_id} className="border-b last:border-b-0">
                  <td className="px-3 py-2 font-mono">{item.fixture_id}</td>
                  <td className="px-3 py-2 font-mono">
                    {item.home_score ?? "?"}–{item.away_score ?? "?"}
                  </td>
                  <td className="px-3 py-2 font-mono">
                    {typeof item.disagreeing_finals === "string"
                      ? item.disagreeing_finals
                      : JSON.stringify(item.disagreeing_finals ?? [])}
                  </td>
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

  async function transitionIncident(id: string, kind: "ACKNOWLEDGED" | "INVESTIGATING" | "CONTAINED") {
    setBusyId(id);
    setError(null);
    try {
      await postProviderIntegrity(`provider-incidents/${encodeURIComponent(id)}/actions`, {
        kind,
        reason: `Marked ${kind} via Provider Integrity Admin`,
      });
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to mark incident ${kind}`);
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
            <p className="mf-muted text-sm">Detected provider integrity incidents, containment status, and owner actions.</p>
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
                  <th className="px-3 py-2">Root Cause</th>
                  <th className="px-3 py-2">Scope</th>
                  <th className="px-3 py-2">Severity</th>
                  <th className="px-3 py-2">State</th>
                  <th className="px-3 py-2">Opened</th>
                  <th className="px-3 py-2">Action</th>
                </tr>
              </thead>
              <tbody>
                {incidents.map((item) => (
                  <tr key={item.incident_id} className="border-b last:border-b-0">
                    <td className="px-3 py-2 font-mono">
                      <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.provider_code)}`}>{item.provider_code}</Link>
                    </td>
                    <td className="px-3 py-2 font-mono">{item.root_cause_key}</td>
                    <td className="px-3 py-2 font-mono">{item.scope_kind}:{item.scope_value}</td>
                    <td className="px-3 py-2">{item.severity}</td>
                    <td className="px-3 py-2 font-mono">{item.current_state}</td>
                    <td className="px-3 py-2">{item.opened_at}</td>
                    <td className="px-3 py-2">
                      {item.current_state !== "RESOLVED" ? (
                        <div className="flex flex-wrap gap-1">
                          {!item.acknowledged_at ? (
                            <button
                              type="button"
                              disabled={busyId === item.incident_id}
                              onClick={() => void transitionIncident(item.incident_id, "ACKNOWLEDGED")}
                              className="rounded-sm border px-2 py-1 text-[11px] disabled:opacity-50"
                            >
                              Acknowledge
                            </button>
                          ) : null}
                          {item.current_state === "DETECTED" || item.current_state === "REOPENED" ? (
                            <button
                              type="button"
                              disabled={busyId === item.incident_id}
                              onClick={() => void transitionIncident(item.incident_id, "INVESTIGATING")}
                              className="rounded-sm border px-2 py-1 text-[11px] disabled:opacity-50"
                            >
                              Investigate
                            </button>
                          ) : null}
                          {item.current_state !== "CONTAINED" && item.current_state !== "VERIFYING" ? (
                            <button
                              type="button"
                              disabled={busyId === item.incident_id}
                              onClick={() => void transitionIncident(item.incident_id, "CONTAINED")}
                              className="rounded-sm border px-2 py-1 text-[11px] disabled:opacity-50"
                            >
                              Contain
                            </button>
                          ) : null}
                        </div>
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

export function ProviderRemediationPanel({
  events,
  manifests,
}: {
  events: ProviderRemediationEvent[];
  manifests: ProviderDeletionManifest[];
}) {
  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Remediation &amp; Deletion Manifests</h1>
          <p className="mf-muted text-sm">Governed remediation event receipts and fixture deletion manifests across providers.</p>
        </div>
      </header>
      <ProviderSubnav />
      <section aria-labelledby="remediation-events-heading" className="my-4">
        <h2 id="remediation-events-heading" className="mb-2 text-base font-semibold">Remediation Events ({events.length})</h2>
        {events.length === 0 ? (
          <EmptyMessage title="No remediation events" detail="No governed remediation events have been recorded." />
        ) : (
          <div className="overflow-x-auto rounded-sm border">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b bg-[var(--high)]">
                  <th className="px-3 py-2">Provider</th>
                  <th className="px-3 py-2">Kind</th>
                  <th className="px-3 py-2">Actor</th>
                  <th className="px-3 py-2">Reason</th>
                  <th className="px-3 py-2">Created</th>
                </tr>
              </thead>
              <tbody>
                {events.map((item) => (
                  <tr key={item.event_id} className="border-b last:border-b-0">
                    <td className="px-3 py-2 font-mono">
                      <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.provider_code)}`}>{item.provider_code}</Link>
                    </td>
                    <td className="px-3 py-2 font-mono">{item.kind}</td>
                    <td className="px-3 py-2">{item.actor}</td>
                    <td className="px-3 py-2">{item.reason}</td>
                    <td className="px-3 py-2">{item.created_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="deletion-manifests-heading" className="my-4">
        <h2 id="deletion-manifests-heading" className="mb-2 text-base font-semibold">Deletion Manifests ({manifests.length})</h2>
        {manifests.length === 0 ? (
          <EmptyMessage title="No deletion manifests" detail="No fixture deletion manifests have been recorded." />
        ) : (
          <div className="overflow-x-auto rounded-sm border">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b bg-[var(--high)]">
                  <th className="px-3 py-2">Manifest SHA-256</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2">Fixtures</th>
                  <th className="px-3 py-2">Created</th>
                  <th className="px-3 py-2">Executed</th>
                </tr>
              </thead>
              <tbody>
                {manifests.map((m) => (
                  <tr key={m.manifest_sha256} className="border-b last:border-b-0">
                    <td className="px-3 py-2 font-mono">{m.manifest_sha256.slice(0, 16)}…</td>
                    <td className="px-3 py-2">{m.status}</td>
                    <td className="px-3 py-2">{m.fixture_count}</td>
                    <td className="px-3 py-2">{m.created_at}</td>
                    <td className="px-3 py-2">{m.executed_at ?? "Pending"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
