"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { EmptyMessage } from "@/components/resolution/section-state";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import {
  postProviderIntegrity,
  type ProviderDetailResponse,
  type ProviderFindingItem,
  type ProviderMetricAssessment,
  type ProviderReinstatementResponse,
} from "@/lib/provider-integrity";

const TRUST_STATES = ["CONDITIONAL", "RESTRICTED", "SUSPENDED"] as const;
const CANONICAL_LEVELS = ["FULL", "STAGING_ONLY", "NONE"] as const;
const MODEL_INPUT_LEVELS = ["FULL", "NONE"] as const;
const CAUSES = ["OPERATIONAL", "LICENSING", "INTEGRITY"] as const;

function ProviderActionForm({
  code,
  controlSeq,
}: {
  code: string;
  controlSeq: number;
}) {
  const router = useRouter();
  const [state, setState] = useState<string>("RESTRICTED");
  const [canonicalLevel, setCanonicalLevel] = useState<string>("STAGING_ONLY");
  const [modelInputLevel, setModelInputLevel] = useState<string>("NONE");
  const [cause, setCause] = useState<string>("OPERATIONAL");
  const [reason, setReason] = useState<string>("");
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const payload = {
    kind: "TRUST",
    channel: "ALL",
    scope_kind: "PROVIDER",
    scope_value: "*",
    state,
    canonical_level: canonicalLevel,
    model_input_level: modelInputLevel,
    cause,
    reason,
    expected_control_seq: controlSeq,
  };

  async function runPreview() {
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const result = await postProviderIntegrity(`providers/${encodeURIComponent(code)}/actions/preview`, payload);
      setPreview(result);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : "Preview failed");
    } finally {
      setBusy(false);
    }
  }

  async function runApply() {
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await postProviderIntegrity(`providers/${encodeURIComponent(code)}/actions`, payload);
      setStatusMessage(`Applied TRUST ${state} (${canonicalLevel}/${modelInputLevel}) for ${code}.`);
      setPreview(null);
      router.refresh();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="provider-control-heading" className="my-4 rounded-sm border p-4">
      <h2 id="provider-control-heading" className="mb-2 text-base font-semibold">Owner Control Action</h2>
      <OwnerSessionStatus />
      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <label className="flex flex-col gap-1 text-xs">
          <span>Target State</span>
          <select aria-label="Target State" className="rounded-sm border bg-transparent px-2 py-1.5" value={state} onChange={(e) => setState(e.target.value)}>
            {TRUST_STATES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs">
          <span>Canonical Level</span>
          <select aria-label="Canonical Level" className="rounded-sm border bg-transparent px-2 py-1.5" value={canonicalLevel} onChange={(e) => setCanonicalLevel(e.target.value)}>
            {CANONICAL_LEVELS.map((l) => <option key={l} value={l}>{l}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs">
          <span>Model Input Level</span>
          <select aria-label="Model Input Level" className="rounded-sm border bg-transparent px-2 py-1.5" value={modelInputLevel} onChange={(e) => setModelInputLevel(e.target.value)}>
            {MODEL_INPUT_LEVELS.map((l) => <option key={l} value={l}>{l}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs">
          <span>Cause</span>
          <select aria-label="Cause" className="rounded-sm border bg-transparent px-2 py-1.5" value={cause} onChange={(e) => setCause(e.target.value)}>
            {CAUSES.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs">
          <span>Reason</span>
          <input
            aria-label="Reason"
            type="text"
            className="rounded-sm border bg-transparent px-2 py-1.5"
            placeholder="Reason for state change"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </label>
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" disabled={busy || !reason.trim()} onClick={() => void runPreview()} className="rounded-sm border px-3 py-1.5 text-xs font-medium disabled:opacity-50">
          Preview Impact
        </button>
        <button type="button" disabled={busy || !reason.trim()} onClick={() => void runApply()} className="rounded-sm bg-[var(--primary)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50">
          Apply Decision
        </button>
      </div>
      {errorMessage ? <p role="alert" className="mt-2 text-xs text-red-600">{errorMessage}</p> : null}
      {statusMessage ? <p role="status" className="mt-2 text-xs text-green-700">{statusMessage}</p> : null}
      {preview ? (
        <pre className="mt-3 overflow-x-auto rounded-sm bg-[var(--high)] p-2 text-[11px]">{JSON.stringify(preview, null, 2)}</pre>
      ) : null}
    </section>
  );
}

export function ProviderDetailPanel({
  detail,
  assessments,
  findings,
  reinstatement,
  initialOwnerExpiry,
}: {
  detail: ProviderDetailResponse;
  assessments?: ProviderMetricAssessment[];
  findings: ProviderFindingItem[];
  reinstatement?: ProviderReinstatementResponse;
  initialOwnerExpiry: string | null;
}) {
  const assessmentList = assessments ?? [];

  return (
    <OwnerSessionProvider initialExpiry={initialOwnerExpiry}>
      <div className="page sync-admin">
        <header className="page-heading">
          <div>
            <h1>{detail.name} ({detail.code})</h1>
            <p className="mf-muted text-sm">
              Type: {detail.source_type} · Control sequence #{detail.control_seq}
            </p>
          </div>
        </header>

        <ProviderSubnav providerCode={detail.code} />

        <section aria-labelledby="provider-permissions-heading" className="my-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="rounded-sm border p-3 text-xs">
            <div className="mf-muted">FETCH</div>
            <div className="mt-1 font-mono text-sm font-semibold">{detail.effective.fetch}</div>
          </div>
          <div className="rounded-sm border p-3 text-xs">
            <div className="mf-muted">CANONICAL</div>
            <div className="mt-1 font-mono text-sm font-semibold">{detail.effective.canonical}</div>
          </div>
          <div className="rounded-sm border p-3 text-xs">
            <div className="mf-muted">MODEL_INPUT</div>
            <div className="mt-1 font-mono text-sm font-semibold">{detail.effective.model_input}</div>
          </div>
        </section>

        <ProviderActionForm code={detail.code} controlSeq={detail.control_seq} />

        {reinstatement ? (
          <section aria-labelledby="provider-reinstatement-heading" className="my-4 rounded-sm border p-4">
            <h2 id="provider-reinstatement-heading" className="mb-2 text-base font-semibold">Reinstatement Readiness</h2>
            <ul className="space-y-1 text-xs">
              {reinstatement.requirements.map((req) => (
                <li key={req.key} className="flex items-center gap-2">
                  <span className="font-mono">{req.met ? "[MET]" : "[BLOCKED]"}</span>
                  <span>{req.key}</span>
                  {req.open !== undefined ? <span className="mf-muted">({req.open} open)</span> : null}
                  {req.count !== undefined ? <span className="mf-muted">({req.count})</span> : null}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <section aria-labelledby="provider-assessments-heading" className="my-4">
          <h2 id="provider-assessments-heading" className="mb-2 text-base font-semibold">Recent Assessments</h2>
          {assessmentList.length === 0 ? (
            <EmptyMessage title="No assessments recorded" detail="Run a provider integrity assessment to populate coverage and health." />
          ) : (
            <div className="overflow-x-auto rounded-sm border">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b bg-[var(--high)]">
                    <th className="px-3 py-2">Kind</th>
                    <th className="px-3 py-2">Policy</th>
                    <th className="px-3 py-2">Population</th>
                    <th className="px-3 py-2">Finished</th>
                  </tr>
                </thead>
                <tbody>
                  {assessmentList.map((a) => (
                    <tr key={a.assessment_id} className="border-b last:border-b-0">
                      <td className="px-3 py-2 font-mono">{a.kind}</td>
                      <td className="px-3 py-2 font-mono">v{a.policy_version}</td>
                      <td className="px-3 py-2">{a.population_count ?? 0}</td>
                      <td className="px-3 py-2">{a.finished_at ?? "In progress"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section aria-labelledby="provider-findings-heading" className="my-4">
          <h2 id="provider-findings-heading" className="mb-2 text-base font-semibold">Findings ({findings.length})</h2>
          {findings.length === 0 ? (
            <EmptyMessage title="No findings" detail="No integrity findings are currently recorded for this provider." />
          ) : (
            <div className="overflow-x-auto rounded-sm border">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b bg-[var(--high)]">
                    <th className="px-3 py-2">Check</th>
                    <th className="px-3 py-2">Outcome</th>
                    <th className="px-3 py-2">Status</th>
                    <th className="px-3 py-2">Subject</th>
                    <th className="px-3 py-2">Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {findings.map((f) => (
                    <tr key={f.finding_id} className="border-b last:border-b-0">
                      <td className="px-3 py-2 font-mono">{f.check_code}</td>
                      <td className="px-3 py-2">{f.outcome ?? "—"}</td>
                      <td className="px-3 py-2">{f.status}</td>
                      <td className="px-3 py-2 font-mono">{f.subject_kind}:{f.subject_id}</td>
                      <td className="px-3 py-2">{f.status_reason ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </OwnerSessionProvider>
  );
}
