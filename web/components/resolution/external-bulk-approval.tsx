"use client";

import { useEffect, useRef, useState } from "react";
import { failureFromException, type AdminFailure } from "@/lib/admin-errors";
import { resolutionApi, type BatchOutcome, type BulkCategory, type BulkOutcome, type BulkProposal, type Decision, type Preview } from "@/lib/resolution";
import { plainLabel } from "@/lib/resolution-url";
import { associationExplanation, associationTime } from "@/components/external-association";
import { SectionFailure } from "@/components/resolution/section-state";

// Bulk confirmation of external prediction associations. Every record is previewed
// and revalidated by the backend on its own; the backend refuses any record that is
// not a confirmation of its exact proposed fixture, so this list only explains.

export const EXTERNAL_BULK_LIMIT = 100;
export const CATEGORY_LABELS: Record<BulkCategory, string> = { CONTEXTUAL_MATCH: "Contextual Matches", NEEDS_REVIEW: "Needs Review" };
export type BulkRow = { case_key: string; title: string; subtitle: string; proposal: BulkProposal };
type Prepared = Preview & { request_id: string };
type Excluded = { case_key: string; error: string; outcome: BulkOutcome };

const RESULT_GROUPS: { outcome: BulkOutcome; label: string }[] = [
  { outcome: "APPROVED", label: "Approved" },
  { outcome: "ALREADY_RESOLVED", label: "Already resolved" },
  { outcome: "NEEDS_INDIVIDUAL_REVIEW", label: "Skipped — needs individual review" },
  { outcome: "FAILED", label: "Failed" },
];
const DEFAULT_REASON = "Reviewed each listed pick and confirmed its proposed fixture in bulk.";

export function AssociationLine({ row }: { row: BulkRow }) {
  const candidate = row.proposal.candidate;
  return <div className="grid gap-1">
    <p><span className="mf-muted">External pick:</span> <strong>{row.title}</strong>{row.subtitle && <span className="mf-muted"> · {row.subtitle}</span>}</p>
    <p><span className="mf-muted">MatchForge fixture:</span> {candidate ? <>{candidate.home_team} vs {candidate.away_team} · {candidate.competition} · {associationTime(candidate.kickoff_at)}</> : "None proposed"}</p>
    <p className="mf-muted text-xs">
      {row.proposal.review_reason && <>Reason: {associationExplanation(row.proposal.review_reason) ?? plainLabel(row.proposal.review_reason)} · </>}
      {candidate && <>Identity {plainLabel(candidate.identity_status)} · Date {plainLabel(candidate.date_relation ?? "UNKNOWN")} · Competition {plainLabel(candidate.competition_relation ?? "UNKNOWN")}</>}
    </p>
  </div>;
}

export function ExternalBulkApproval({ rows, onClose, onFinished }: { rows: BulkRow[]; onClose: () => void; onFinished: (outcomes: BatchOutcome[]) => void }) {
  const [reason, setReason] = useState(DEFAULT_REASON);
  const [prepared, setPrepared] = useState<Prepared[]>([]), [excluded, setExcluded] = useState<Excluded[]>([]);
  const [checked, setChecked] = useState(false), [busy, setBusy] = useState(false);
  const [token, setToken] = useState(""), [approved, setApproved] = useState(false);
  const [failure, setFailure] = useState<AdminFailure>(), [outcomes, setOutcomes] = useState<BatchOutcome[]>();
  const controller = useRef<AbortController | null>(null);
  const dialog = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialog.current?.focus();
    return () => {
      controller.current?.abort();
      if (previous?.isConnected) previous.focus();
    };
  }, []);
  const byKey = new Map(rows.map((row) => [row.case_key, row]));
  const ready = prepared.filter((item) => item.allowed);
  const reset = () => { controller.current?.abort(); setPrepared([]); setExcluded([]); setChecked(false); setApproved(false); setFailure(undefined); };

  const check = async () => {
    reset(); setBusy(true);
    const abort = new AbortController(); controller.current = abort;
    // Only the exact proposed fixture each row showed is sent; nothing is chosen here.
    const decisions: Decision[] = rows.map((row) => ({ case_key: row.case_key, action: "APPROVE", reason: reason.trim(), candidate: { fixture_id: row.proposal.fixture_id ?? "" } }));
    try {
      const response = await resolutionApi.batchPreview(decisions, abort.signal);
      if (abort.signal.aborted) return;
      setPrepared(response.previews.map((item) => ({ ...item, request_id: crypto.randomUUID() })));
      setExcluded([...response.errors, ...response.previews.filter((item) => !item.allowed).map((item) => ({ case_key: item.case_key, outcome: "NEEDS_INDIVIDUAL_REVIEW" as const, error: plainLabel(String(item.qualification.reason ?? "Not qualified")) }))]);
      setChecked(true);
    } catch (error) { if (!abort.signal.aborted) setFailure(failureFromException(error)); }
    finally { if (!abort.signal.aborted) setBusy(false); }
  };
  const apply = async () => {
    setBusy(true); setFailure(undefined);
    // Request IDs stay fixed, so retrying after an unknown outcome replays, never repeats.
    const requests: Decision[] = ready.map((item) => ({ case_key: item.case_key, action: item.action, reason: item.reason, candidate: item.candidate, evidence_version: item.evidence_version, request_id: item.request_id, approved: true }));
    try {
      const result = await resolutionApi.batchApply(requests, token);
      const all = [...result.outcomes, ...excluded.map((item): BatchOutcome => ({ case_key: item.case_key, status: "BLOCKED", outcome: item.outcome, error: item.error }))];
      setOutcomes(all); setToken(""); setApproved(false); onFinished(all);
    } catch (error) { setFailure(failureFromException(error)); setApproved(false); }
    finally { setBusy(false); }
  };
  const categories = (["CONTEXTUAL_MATCH", "NEEDS_REVIEW"] as const).map((category) => ({ category, rows: rows.filter((row) => row.proposal.category === category) })).filter((group) => group.rows.length);

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      if (!busy) { event.preventDefault(); onClose(); }
      return;
    }
    if (event.key !== "Tab" || !dialog.current) return;
    const focusables = [...dialog.current.querySelectorAll<HTMLElement>(
      'a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex="-1"])',
    )].filter((element) => {
      if ("disabled" in element && Boolean((element as HTMLButtonElement).disabled)) return false;
      if (element.closest("[hidden]") || element.closest("fieldset[disabled]")) return false;
      const details = element.closest("details");
      return !details || details.open || element.tagName === "SUMMARY";
    });
    if (focusables.length === 0) {
      event.preventDefault();
      dialog.current.focus();
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (event.shiftKey) {
      if (active === first || active === dialog.current || !dialog.current.contains(active)) {
        event.preventDefault();
        last.focus();
      }
    } else if (active === last || !dialog.current.contains(active)) {
      event.preventDefault();
      first.focus();
    }
  };

  return <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4" onKeyDown={onKeyDown}>
    <div ref={dialog} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby="bulk-approval-title" className="grid max-h-[90vh] w-full max-w-3xl gap-3 overflow-y-auto bg-[var(--surface,var(--container))] p-4 shadow-lg">
      <div className="flex items-center justify-between gap-2">
        <h3 id="bulk-approval-title" className="font-semibold">Approve {rows.length} fixture association{rows.length === 1 ? "" : "s"}</h3>
        <button type="button" className="mf-button" disabled={busy} onClick={onClose}>Close</button>
      </div>
      <p className="mf-muted text-sm">External-only: each approval associates one pick with its proposed MatchForge fixture for settlement. Canonical fixtures, teams, mappings, forecasts and history are unchanged. Every record is revalidated when you submit; any that changed, became ambiguous or needs an identity or result decision is skipped and stays open.</p>
      {outcomes ? <section aria-label="Bulk approval results" className="grid gap-2">
        <p role="status"><strong>{outcomes.filter((item) => item.outcome === "APPROVED").length} approved</strong>, {outcomes.filter((item) => item.outcome === "ALREADY_RESOLVED").length} already resolved, {outcomes.filter((item) => item.outcome === "NEEDS_INDIVIDUAL_REVIEW").length} skipped, {outcomes.filter((item) => item.outcome === "FAILED").length} failed.</p>
        {RESULT_GROUPS.map((group) => {
          const items = outcomes.filter((item) => item.outcome === group.outcome);
          return items.length ? <details key={group.outcome} open={group.outcome !== "APPROVED"}><summary>{group.label} ({items.length})</summary>
            <ul className="grid gap-1 pl-4">{items.map((item) => <li key={item.case_key}>{byKey.get(item.case_key)?.title ?? item.case_key}{item.error && <> — {item.error}</>}</li>)}</ul>
          </details> : null;
        })}
        <p className="mf-muted text-sm">Failed records stay selected; retrying is safe. Skipped records need a decision on their own case.</p>
      </section> : <>
        {categories.map((group) => <section key={group.category} aria-label={CATEGORY_LABELS[group.category]} className="grid gap-2">
          <h4 className="font-semibold">{CATEGORY_LABELS[group.category]} ({group.rows.length})</h4>
          <ol className="grid gap-2">{group.rows.map((row) => {
            const blocked = excluded.find((item) => item.case_key === row.case_key);
            return <li key={row.case_key} className="mf-notice">
              <AssociationLine row={row} />
              {checked && <p className={blocked ? "text-sm text-[var(--error)]" : "text-sm"}>{blocked ? `Excluded (${plainLabel(blocked.outcome)}): ${blocked.error}` : "Ready to approve"}</p>}
            </li>;
          })}</ol>
        </section>)}
        <form className="grid gap-2" onSubmit={(event) => { event.preventDefault(); void check(); }}>
          <label className="grid gap-1">Reason recorded with every approval<textarea required maxLength={2000} value={reason} disabled={busy} onChange={(event) => { reset(); setReason(event.target.value); }} /></label>
          {!checked && <button type="submit" className="mf-button mf-button-primary justify-self-start" disabled={busy || !reason.trim()}>{busy ? "Checking…" : "Check selected records"}</button>}
        </form>
        {checked && <section aria-label="Confirm bulk approval" className="grid gap-2">
          <p><strong>{ready.length} ready</strong>, {excluded.length} excluded and left unresolved.</p>
          {ready.length > 0 && <>
            <label className="grid gap-1">Owner credential<input type="password" autoComplete="off" value={token} disabled={busy} onChange={(event) => setToken(event.target.value)} /></label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={approved} disabled={busy} onChange={(event) => setApproved(event.target.checked)} />I confirm each listed association ({ready.length}).</label>
            <button type="button" className="mf-button mf-button-primary justify-self-start" disabled={busy || !approved || !token} onClick={() => void apply()}>{busy ? "Approving…" : `Approve ${ready.length} association${ready.length === 1 ? "" : "s"}`}</button>
          </>}
        </section>}
      </>}
      {failure && <SectionFailure failure={failure} what="Bulk approval" />}
    </div>
  </div>;
}
