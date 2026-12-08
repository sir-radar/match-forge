"use client";

import { useEffect, useRef, useState } from "react";
import { failureFromException, type AdminFailure } from "@/lib/admin-errors";
import { resolutionApi, type Decision, type Preview } from "@/lib/resolution";
import { plainLabel } from "@/lib/resolution-url";
import { SectionFailure } from "@/components/resolution/section-state";

// Compatible batches only: every case is previewed and qualified on its own,
// overlapping effects are blocked by the backend, and each result is reported.
const ACTIONS = [
  { action: "REVALIDATE", label: "Recheck after changes" },
  { action: "REQUEST_EVIDENCE", label: "Request more evidence" },
  { action: "DEFER", label: "Defer review" },
  { action: "BLOCK", label: "Mark as blocked" },
];
type Prepared = Preview & { request_id: string };

export function BatchReview({ keys, clear, onApplied }: { keys: string[]; clear: () => void; onApplied: () => void }) {
  const [action, setAction] = useState(ACTIONS[0].action), [reason, setReason] = useState("");
  const [prepared, setPrepared] = useState<Prepared[]>([]), [blocked, setBlocked] = useState<{ case_key: string; error: string }[]>([]);
  const [failure, setFailure] = useState<AdminFailure>(), [busy, setBusy] = useState(false);
  const [token, setToken] = useState(""), [approved, setApproved] = useState(false);
  const [results, setResults] = useState<Record<string, unknown>[]>();
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const reset = () => { controller.current?.abort(); setPrepared([]); setBlocked([]); setFailure(undefined); setApproved(false); setResults(undefined); };
  const qualified = prepared.filter((item) => item.allowed);

  const preview = async () => {
    reset(); setBusy(true);
    const abort = new AbortController(); controller.current = abort;
    try {
      const response = await resolutionApi.batchPreview(keys.map((case_key) => ({ case_key, action, reason: reason.trim(), candidate: {} })), abort.signal);
      if (!abort.signal.aborted) { setPrepared(response.previews.map((item) => ({ ...item, request_id: crypto.randomUUID() }))); setBlocked(response.errors); }
    } catch (error) { if (!abort.signal.aborted) setFailure(failureFromException(error)); }
    finally { if (!abort.signal.aborted) setBusy(false); }
  };
  const apply = async () => {
    setBusy(true); setFailure(undefined);
    const requests: Decision[] = qualified.map((item) => ({ case_key: item.case_key, action: item.action, reason: item.reason, candidate: item.candidate, evidence_version: item.evidence_version, request_id: item.request_id, approved: true }));
    try { setResults((await resolutionApi.batchApply(requests, token)).items); setToken(""); setApproved(false); onApplied(); }
    catch (error) { setFailure(failureFromException(error)); setApproved(false); }
    finally { setBusy(false); }
  };

  return <section aria-label="Batch review" className="mf-notice grid gap-3">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="font-semibold">{keys.length} selected cases (up to 20)</h3><button type="button" className="mf-button" disabled={busy} onClick={clear}>Clear selection</button></div>
    {results ? <div role="status" className="grid gap-1">
      <strong>{results.filter((item) => item.status === "SUCCEEDED").length} applied, {results.filter((item) => item.status !== "SUCCEEDED").length} not applied</strong>
      <ul>{results.map((item) => <li key={String(item.case_key)}>{String(item.case_key)}: {item.status === "SUCCEEDED" ? "Applied" : `Not applied — ${String(item.error)}`}</li>)}</ul>
      <p className="mf-muted text-sm">Retrying the same approval is safe: each case keeps its own request ID.</p>
    </div> : <form className="resolution-form" onSubmit={(event) => { event.preventDefault(); void preview(); }}>
      <fieldset className="grid gap-2" disabled={busy}>
        <label>Action for every selected case<select value={action} onChange={(event) => { reset(); setAction(event.target.value); }}>{ACTIONS.map((item) => <option key={item.action} value={item.action}>{item.label}</option>)}</select></label>
        <label>Why<textarea required maxLength={2000} value={reason} onChange={(event) => { reset(); setReason(event.target.value); }} /></label>
        <button type="submit" className="mf-button mf-button-primary" disabled={busy || !reason.trim()}>Preview each case</button>
      </fieldset>
    </form>}
    {failure && <SectionFailure failure={failure} what="Batch" />}
    {!results && (prepared.length > 0 || blocked.length > 0) && <section aria-label="Batch preview" className="grid gap-2">
      <p><strong>{qualified.length} ready</strong>, {prepared.length - qualified.length + blocked.length} excluded.</p>
      <ul className="grid gap-1">
        {prepared.map((item) => <li key={item.case_key}>{item.case_key}: {item.allowed ? "Ready" : `Excluded — ${plainLabel(String(item.qualification.reason ?? ""))}`}</li>)}
        {blocked.map((item) => <li key={item.case_key}>{item.case_key}: Excluded — {item.error}</li>)}
      </ul>
      {!!qualified.length && <>
        <label>Owner credential<input type="password" autoComplete="off" value={token} disabled={busy} onChange={(event) => setToken(event.target.value)} /></label>
        <label className="flex-row items-center gap-2"><input type="checkbox" checked={approved} disabled={busy} onChange={(event) => setApproved(event.target.checked)} />I approve these {qualified.length} changes.</label>
        <button type="button" className="mf-button mf-button-primary" disabled={busy || !approved || !token} onClick={() => void apply()}>Apply to {qualified.length} cases</button>
      </>}
    </section>}
  </section>;
}
