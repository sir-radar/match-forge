"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, useTransition } from "react";
import { failureFromException, type AdminFailure, type AdminResult } from "@/lib/admin-errors";
import { resolutionApi, type CaseDetail, type Decision, type GuidedAction, type Preview } from "@/lib/resolution";
import { parseExternalAssociationCandidate } from "@/lib/contracts";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { plainLabel, type ResolutionQuery } from "@/lib/resolution-url";
import { safeHttpUrl } from "@/lib/url";
import { SectionFailure } from "@/components/resolution/section-state";
import { associationExplanation, associationRefresh, associationTime, CandidateChecks } from "@/components/external-association";

// In-page case review: the problem first, the recommended fix prepopulated,
// a preview of the exact change, and owner approval only when applying.

export function CaseReview({ caseKey, detail, go, recorded, onApplied }: {
  caseKey: string;
  detail: AdminResult<CaseDetail>;
  go: (next: Partial<ResolutionQuery>) => void;
  recorded?: Recorded;
  onApplied: (outcome: Recorded) => void;
}) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  if (!detail.ok) return <SectionFailure failure={detail.error} what="This case" />;
  const { guidance } = detail.data;
  const decision = detail.data.decision as Record<string, unknown> | null | undefined;
  const problem = (caseKey.startsWith("external_prediction:") && associationExplanation(decision?.reason)) || guidance.problem;
  const eligible = guidance.actions.filter((action) => action.eligible);
  const unavailable = guidance.actions.filter((action) => !action.eligible);
  return <article aria-labelledby={`review-${caseKey}`} className="grid gap-4 py-3">
    <header className="grid gap-1">
      <h3 id={`review-${caseKey}`} ref={heading} tabIndex={-1} className="text-base font-semibold">{problem}</h3>
      <p className="mf-muted text-sm">Handled by {guidance.owner}. {guidance.expected_impact}</p>
    </header>
    {!!guidance.blockers.length && <div className="mf-notice mf-notice-warning"><strong>What blocks progress</strong><ul className="list-disc pl-5">{guidance.blockers.map((item) => <li key={item}>{item}</li>)}</ul></div>}
    {!!guidance.missing_evidence.length && <div className="mf-notice"><strong>Evidence still needed</strong><ul className="list-disc pl-5">{guidance.missing_evidence.map((item) => <li key={item}>{item}</li>)}</ul></div>}
    <Facts detail={detail.data} />
    {recorded && <div role="status" className="mf-notice mf-notice-success">
      <strong>Decision recorded: {recorded.label}</strong>
      <p>Outcome: {plainLabel(recorded.status)}. Downstream: {plainLabel(recorded.downstream.split(";")[0])}.</p>
      <p className="mf-muted text-sm">{guidance.downstream} This page shows each step as its worker verifies it; recheck to see progress.</p>
    </div>}
    {eligible.length ? <ActionPanel key={detail.data.evidence_version} caseKey={caseKey} actions={eligible} recommended={guidance.recommended} onApplied={onApplied} />
      : <p className="mf-notice">No action is available for this case right now.</p>}
    {!!unavailable.length && <details><summary>Actions not available ({unavailable.length})</summary>
      <ul className="grid gap-1 pl-5">{unavailable.map((action) => <li key={action.action}><strong>{action.label}</strong>: {action.blocked_reason}</li>)}</ul></details>}
    <div className="flex flex-wrap gap-2">
      <button type="button" className="mf-button" disabled={pending} onClick={() => start(() => router.refresh())}>{pending ? "Rechecking…" : "Recheck evidence"}</button>
      <button type="button" className="mf-button" onClick={() => go({ tab: "history", key: caseKey, q: "", status: "", provider: "", kind: "", page: 1, open: "" })}>Show history for this case</button>
    </div>
    <details><summary className="mf-muted text-sm">Technical details &amp; raw evidence</summary><pre className="resolution-json">{JSON.stringify(detail.data, null, 2)}</pre></details>
  </article>;
}

function Facts({ detail }: { detail: CaseDetail }) {
  const work = [...((detail.recovery_work as unknown[]) ?? []), ...((detail.file_recovery_work as unknown[]) ?? []), ...((detail.parity_work as unknown[]) ?? [])] as Record<string, unknown>[];
  const downstream = (detail.downstream_work ?? {}) as Record<string, unknown>;
  const review = detail.latest_review as Record<string, unknown> | null;
  const candidates = distinctCandidates(Array.isArray(detail.candidates) ? detail.candidates as Record<string, unknown>[] : []);
  const external = detail.case_key.startsWith("external_prediction:");
  const sameEvent = detail.same_event as Record<string, unknown> | null | undefined;
  return <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[max-content_1fr]">
    <dt className="mf-muted">Status</dt><dd>{plainLabel(detail.status)}</dd>
    {detail.case_key.startsWith("fixture_discovery:") && <DiscoveryFacts detail={detail} />}
    {external && detail.source ? <ExternalFacts detail={detail} /> : null}
    {review && <><dt className="mf-muted">Last decision</dt><dd>{plainLabel(String(review.action))} — {String(review.reason)} ({new Date(String(review.recorded_at)).toLocaleString("en-GB", { timeZone: DISPLAY_TIME_ZONE })})</dd></>}
    {!!candidates.length && <><dt className="mf-muted">Candidates</dt><dd><ul className="space-y-2">{(external ? candidates : candidates.slice(0, 10)).map((item, index) => <li key={index}>{external ? <ExternalCaseCandidate item={item} /> : candidateLabel(item)}</li>)}</ul></dd></>}
    {!!work.length && <><dt className="mf-muted">Recovery work</dt><dd>{work.slice(0, 5).map((item) => plainLabel(String(item.state))).join(", ")}</dd></>}
    {downstream.status !== undefined && <><dt className="mf-muted">Downstream</dt><dd>{plainLabel(String(downstream.status))}</dd></>}
    {sameEvent && <><dt className="mf-muted">Same match</dt><dd><SameEvent cluster={sameEvent} /></dd></>}
    {Array.isArray(detail.claims) && <><dt className="mf-muted">Claims</dt><dd><ResultClaims claims={detail.claims as Record<string, unknown>[]} /></dd></>}
    {typeof detail.current_route === "string" && <><dt className="mf-muted">Production route</dt><dd>{plainLabel(detail.current_route)}</dd></>}
    {typeof detail.rehearsal_status === "string" && <><dt className="mf-muted">Latest rehearsal</dt><dd>{plainLabel(detail.rehearsal_status)}</dd></>}
    {Array.isArray(detail.verification_history) && !!detail.verification_history.length && <><dt className="mf-muted">Rechecks</dt><dd><ul>{(detail.verification_history as Record<string, unknown>[]).slice(0, 5).map((item, index) => <li key={index}>{plainLabel(String(item.state))}{item.verified_at ? ` · ${new Date(String(item.verified_at)).toLocaleString("en-GB", { timeZone: DISPLAY_TIME_ZONE })}` : ""}</li>)}</ul></dd></>}
  </dl>;
}

function DiscoveryFacts({ detail }: { detail: CaseDetail }) {
  return <>
    <dt className="mf-muted">Last attempt</dt><dd>{typeof detail.last_attempt_at === "string" ? associationTime(detail.last_attempt_at) : "Unavailable"}</dd>
    <dt className="mf-muted">Next eligible retry</dt><dd>{typeof detail.next_attempt_at === "string" ? associationTime(detail.next_attempt_at) : "None scheduled"}</dd>
    <dt className="mf-muted">Retained source snapshot</dt><dd className="break-all">{typeof detail.source_snapshot_id === "string" ? detail.source_snapshot_id : "Unavailable"}</dd>
    <dt className="mf-muted">Candidate Soccerway IDs</dt><dd>{Array.isArray(detail.candidate_provider_match_ids) && detail.candidate_provider_match_ids.length ? detail.candidate_provider_match_ids.join(", ") : "None verified"}</dd>
  </>;
}

function ExternalFacts({ detail }: { detail: CaseDetail }) {
  const source = detail.source as Record<string, unknown>;
  const decision = detail.decision as Record<string, unknown> | undefined;
  return <>
    <dt className="mf-muted">Source fixture</dt><dd>{String(source.home_team_text)} vs {String(source.away_team_text)} · {String(source.competition_text)} · {String(source.prediction_date)}</dd>
    <dt className="mf-muted">Refresh</dt><dd>{associationRefresh(source.refresh_pending === true, detail.status === "NOT_EVALUATED" ? null : externalBasis(detail))}</dd>
    {typeof decision?.policy_version === "string" && <><dt className="mf-muted">Policy</dt><dd className="break-all">{decision.policy_version}</dd></>}
    {typeof detail.last_evaluated_at === "string" && <><dt className="mf-muted">Last evaluation</dt><dd>{associationTime(detail.last_evaluated_at)}</dd></>}
  </>;
}

// The fixtures recording this real match, which one is served and why (Issue #496).
function SameEvent({ cluster }: { cluster: Record<string, unknown> }) {
  const members = Array.isArray(cluster.members) ? cluster.members as Record<string, unknown>[] : [];
  const reasons = Array.isArray(cluster.reasons) ? cluster.reasons as string[] : [];
  return <>
    {plainLabel(String(cluster.status))} · {members.length} fixtures
    {!!reasons.length && <span className="mf-muted"> · {reasons.map(plainLabel).join(", ")}</span>}
    <ul className="pl-5 text-sm">{members.map((member) => <li key={String(member.fixture_id)}>
      {String(member.home)} vs {String(member.away)} · {(member.providers as string[] | undefined)?.join(", ") || "no provider"}
      {member.fixture_id === cluster.representative_fixture_id ? " · served" : ""}
    </li>)}</ul>
  </>;
}

// A disputed result lists the served value beside each source's claim and citations.
function ResultClaims({ claims }: { claims: Record<string, unknown>[] }) {
  return <ul className="space-y-2">{claims.map((claim) => {
    const score = claim.home === null || claim.home === undefined ? "no score" : `${String(claim.home)}–${String(claim.away)}`;
    const citations = Array.isArray(claim.citations) ? claim.citations as Record<string, unknown>[] : [];
    return <li key={String(claim.claim_id)}>
      <strong>{String(claim.source)}</strong> · {plainLabel(String(claim.authority))} · {score}
      {claim.score_basis ? ` · ${plainLabel(String(claim.score_basis))}` : ""}{claim.finality ? ` · ${plainLabel(String(claim.finality))}` : ""}
      {typeof claim.note === "string" && <p className="mf-muted text-sm">{claim.note}</p>}
      {!!citations.length && <ul className="pl-5 text-sm">{citations.map((citation, index) => {
        const href = safeHttpUrl(citation.url);
        const label = String(citation.title ?? citation.url ?? "");
        return <li key={`${String(citation.url ?? "")}-${index}`}>{href ? <a href={href} target="_blank" rel="noreferrer noopener">{label}</a> : label}{citation.sha256 ? " · checksum retained" : " · no retained checksum"}</li>;
      })}</ul>}
    </li>;
  })}</ul>;
}

function externalBasis(detail: CaseDetail): string | null {
  const history = detail.decision_history;
  const last = Array.isArray(history) ? history.at(-1) : null;
  return last?.basis === "REVIEW" ? "REVIEW" : null;
}

function ExternalCaseCandidate({ item }: { item: Record<string, unknown> }) {
  let candidate: ReturnType<typeof parseExternalAssociationCandidate> | undefined;
  try {
    candidate = parseExternalAssociationCandidate(item);
  } catch {
    candidate = undefined;
  }
  return candidate
    ? <CandidateChecks candidate={candidate} />
    : <p>{candidateLabel(item)} · Matching checks unavailable</p>;
}

// Identity candidates are mappings; external candidates are fixtures, often
// listed once per retained record, so they are shown once each.
function distinctCandidates(items: Record<string, unknown>[]) {
  const seen = new Set<string>();
  return items.filter((item) => {
    const key = String(item.effective_fixture_id ?? item.mapping_id ?? JSON.stringify(item));
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
function candidateLabel(item: Record<string, unknown>) {
  if (item.home_team !== undefined) {
    const when = typeof item.kickoff_at === "string" ? new Date(item.kickoff_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: DISPLAY_TIME_ZONE }) : "";
    return [`${String(item.home_team)} vs ${String(item.away_team)}`, item.competition, when, item.identity_status ? plainLabel(String(item.identity_status)) : ""].filter(Boolean).join(" · ");
  }
  return `${String(item.name ?? "Candidate")}${item.provider ? ` (${String(item.provider)})` : ""}${item.reason ? ` — ${plainLabel(String(item.reason))}` : ""}`;
}

type Prepared = Preview & { request_id: string };
export type Recorded = { label: string; status: string; downstream: string };

function ActionPanel({ caseKey, actions, recommended, onApplied }: { caseKey: string; actions: GuidedAction[]; recommended: GuidedAction | null; onApplied: (outcome: Recorded) => void }) {
  const [name, setName] = useState((recommended ?? actions[0]).action);
  const action = actions.find((item) => item.action === name) ?? actions[0];
  const [choice, setChoice] = useState(0);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [prepared, setPrepared] = useState<Prepared>();
  const [failure, setFailure] = useState<AdminFailure>();
  const [token, setToken] = useState(""), [approved, setApproved] = useState(false), [busy, setBusy] = useState(false);
  const preview = useRef<AbortController | null>(null);
  useEffect(() => () => preview.current?.abort(), []);
  const reset = () => { preview.current?.abort(); setPrepared(undefined); setApproved(false); setFailure(undefined); };
  const options = action.options ?? [];
  const candidate = { ...(options[choice]?.value ?? {}), ...fields };
  const missing = (action.fields ?? []).some((field) => !fields[field]?.trim()) || (options.length > 0 && !options[choice]);

  const runPreview = async () => {
    reset(); setBusy(true);
    const controller = new AbortController(); preview.current = controller;
    try {
      const value = await resolutionApi.preview({ case_key: caseKey, action: action.action, reason: reason.trim(), candidate }, controller.signal);
      if (!controller.signal.aborted) setPrepared({ ...value, request_id: crypto.randomUUID() });
    } catch (error) { if (!controller.signal.aborted) setFailure(failureFromException(error)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  };
  const apply = async () => {
    if (!prepared?.allowed || !approved || !token) return;
    setBusy(true); setFailure(undefined);
    const decision: Decision = { case_key: prepared.case_key, action: prepared.action, reason: prepared.reason, candidate: prepared.candidate, evidence_version: prepared.evidence_version, request_id: prepared.request_id, approved: true };
    try {
      const event = await resolutionApi.apply(decision, token);
      const result = ((event.detail as Record<string, unknown>).result ?? {}) as Record<string, unknown>;
      setToken(""); setApproved(false); setPrepared(undefined); setReason("");
      onApplied({ label: action.label, status: String(result.status ?? "RECORDED"), downstream: String(result.downstream_status ?? "NOT_REQUESTED") });
    } catch (error) { setFailure(failureFromException(error)); setApproved(false); }
    finally { setBusy(false); }
  };

  return <form className="resolution-form" aria-label="Resolve this case" onSubmit={(event) => { event.preventDefault(); void runPreview(); }}>
    <fieldset className="grid gap-2" disabled={busy}>
      <legend className="font-semibold">{recommended ? "Recommended action" : "Choose an action"}</legend>
      <label>Action<select value={action.action} onChange={(event) => { reset(); setChoice(0); setFields({}); setName(event.target.value); }}>
        {actions.map((item) => <option key={item.action} value={item.action}>{item.label}{item.action === recommended?.action ? " (recommended)" : ""}</option>)}
      </select></label>
      <p className="mf-muted text-sm">{action.effect}</p>
      {options.length > 0 && <fieldset className="grid gap-1"><legend>{options.length > 1 ? "Choose the retained option" : "Retained option"}</legend>
        {options.map((option, index) => <label key={index} className="flex-row items-start gap-2"><input type="radio" name={`option-${caseKey}`} value={JSON.stringify(option.value)} checked={choice === index} onChange={() => { reset(); setChoice(index); }} /><span>{option.label}<small className="mf-muted block">{option.basis}</small></span></label>)}
      </fieldset>}
      {(action.fields ?? []).includes("recovery_path") && <label>Where the retained copy is (relative to the data directory)<input required maxLength={256} value={fields.recovery_path ?? ""} onChange={(event) => { reset(); setFields({ ...fields, recovery_path: event.target.value }); }} /><span className="mf-muted text-xs">Bytes must match the original checksum; different existing bytes are never overwritten.</span></label>}
      <label>Why<textarea required maxLength={2000} value={reason} placeholder="What you checked and why this action is right" onChange={(event) => { reset(); setReason(event.target.value); }} /></label>
      <button type="submit" className="mf-button mf-button-primary" disabled={busy || !reason.trim() || missing}>{busy && !prepared ? "Checking evidence…" : "Preview the change"}</button>
    </fieldset>
    {failure && <SectionFailure failure={failure} what={action.label} />}
    {prepared && (
      <ApprovalPreviewSection
        prepared={prepared}
        action={action}
        token={token}
        approved={approved}
        busy={busy}
        onTokenChange={setToken}
        onApprovedChange={setApproved}
        onApply={() => void apply()}
      />
    )}
  </form>;
}

function ApprovalPreviewSection({
  prepared,
  action,
  token,
  approved,
  busy,
  onTokenChange,
  onApprovedChange,
  onApply,
}: {
  prepared: Prepared;
  action: GuidedAction;
  token: string;
  approved: boolean;
  busy: boolean;
  onTokenChange: (value: string) => void;
  onApprovedChange: (value: boolean) => void;
  onApply: () => void;
}) {
  return (
    <section aria-label="Approval preview" className="grid gap-2 border-t border-mf-high pt-3">
      <h4 className="font-semibold">{prepared.allowed ? "Ready to apply" : "Blocked"}: {plainLabel(String(prepared.qualification.reason ?? "")).split(";")[0]}</h4>
      <p className="text-sm">{action.effect} Earlier forecasts, evidence and knowledge cutoffs stay unchanged.</p>
      <details><summary>Exact evidence and impact</summary><pre className="resolution-json">{JSON.stringify(prepared.qualification, null, 2)}</pre></details>
      {prepared.allowed && action.approval_required && <>
        <label>Owner credential<input type="password" autoComplete="off" value={token} disabled={busy} onChange={(event) => onTokenChange(event.target.value)} /></label>
        <label className="flex-row items-center gap-2"><input type="checkbox" checked={approved} disabled={busy} onChange={(event) => onApprovedChange(event.target.checked)} />I approve this exact change.</label>
        <button type="button" className="mf-button mf-button-primary" disabled={busy || !approved || !token} onClick={onApply}>{busy ? "Applying…" : `Apply: ${action.label}`}</button>
      </>}
    </section>
  );
}
