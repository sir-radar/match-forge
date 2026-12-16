"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Input } from "@/components/ui/input";
import {
  DuplicateRequestError, duplicateSubmissions, explainReason, getDuplicateSyncRun, previewDuplicates, reverseDuplicates, searchDuplicateCandidates, submitDuplicates,
  type DuplicateAssessment, type DuplicateListing, type DuplicateOutcome, type DuplicateSubmission, type KickoffDecision,
} from "@/lib/fixture-duplicates";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { useResource } from "@/hooks/use-resource";

// Owner Mark as Duplicate. The selection survives date changes, filters and page
// navigation in this tab, so fixtures from different days and competitions can be
// reported together. The API checks the owner on every write.

type DuplicateCandidate = { id: string; label: string; kickoff_at: string; competition: string };

type Selection = {
  items: DuplicateCandidate[]; open: boolean; setOpen: (open: boolean) => void;
  toggle: (item: DuplicateCandidate) => void; replace: (items: DuplicateCandidate[]) => void; has: (id: string) => boolean; clear: () => void; remove: (id: string) => void;
  changed: number; notifyChanged: () => void;
};

const SelectionContext = createContext<Selection | null>(null);
const STORAGE_KEY = "mf-duplicate-selection";
const MAX_SELECTION = 12;

export function DuplicateSelectionProvider({ children, onChanged }: { children: ReactNode; onChanged?: () => void }) {
  const [items, setItems] = useState<DuplicateCandidate[]>([]);
  const [open, setOpen] = useState(false);
  const [changed, setChanged] = useState(0);
  useEffect(() => {
    // Restored after hydration so server and client render the same first frame.
    queueMicrotask(() => {
      try {
        const stored: unknown = JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? "[]");
        if (Array.isArray(stored)) setItems(stored.filter((item): item is DuplicateCandidate => typeof item?.id === "string").slice(0, MAX_SELECTION));
      } catch { /* A malformed stored selection starts empty. */ }
    });
  }, []);
  const save = useCallback((next: DuplicateCandidate[]) => {
    setItems(next);
    try { window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next)); } catch { /* Storage is optional. */ }
  }, []);
  const toggle = useCallback((item: DuplicateCandidate) => {
    setItems((current) => {
      const next = current.some((entry) => entry.id === item.id) ? current.filter((entry) => entry.id !== item.id)
        : current.length >= MAX_SELECTION ? current : [...current, item];
      try { window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next)); } catch { /* Storage is optional. */ }
      return next;
    });
  }, []);
  const notifyChanged = useCallback(() => { setChanged((value) => value + 1); onChanged?.(); }, [onChanged]);
  const value = useMemo<Selection>(() => ({
    items, open, setOpen, toggle, replace: (next) => save(next.slice(0, MAX_SELECTION)), has: (id) => items.some((item) => item.id === id), clear: () => save([]),
    remove: (id) => save(items.filter((item) => item.id !== id)), changed, notifyChanged,
  }), [items, open, toggle, save, changed, notifyChanged]);
  return <SelectionContext.Provider value={value}>{children}</SelectionContext.Provider>;
}

export function useDuplicateSelection(): Selection {
  const value = useContext(SelectionContext);
  if (!value) throw new Error("DuplicateSelectionProvider is missing");
  return value;
}

const when = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: DISPLAY_TIME_ZONE });
const formatWhen = (value: string) => when.format(new Date(value));

// The per-fixture action, on rows' detail panels and wherever a fixture is shown.
export function MarkDuplicateButton({ candidate }: { candidate: DuplicateCandidate }) {
  const selection = useDuplicateSelection();
  const selected = selection.has(candidate.id);
  return <button type="button" className="mark-duplicate" aria-pressed={selected} data-testid="mark-duplicate"
    onClick={() => { selection.toggle(candidate); if (!selected) selection.setOpen(true); }}>
    {selected ? "Selected as duplicate · remove" : "Mark as duplicate"}
  </button>;
}

// Always visible on the Fixtures page and in Admin: opens the duplicate workbench.
export function DuplicateWorkbenchLauncher({ inline = false }: { inline?: boolean }) {
  const selection = useDuplicateSelection();
  const open = inline || selection.open;
  return <section aria-label="Mark as duplicate" className="duplicate-workbench rounded border border-mf-line p-3 my-2">
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="text-base font-semibold">Mark as duplicate</h2>
      <span className="mf-muted text-sm">{selection.items.length} selected · owner only</span>
      {!inline && <button type="button" aria-expanded={open} onClick={() => selection.setOpen(!open)}>{open ? "Hide" : "Report duplicate fixtures"}</button>}
    </div>
    {open && <DuplicateWorkbench />}
  </section>;
}

function DuplicateWorkbench() {
  const selection = useDuplicateSelection();
  return <div className="mt-2 space-y-3">
    <SelectedFixtures />
    <CandidateSearch />
    {selection.items.length >= 2 ? <Comparison key={selection.items.map((item) => item.id).sort().join(".")} /> : <p className="mf-muted text-sm">Select at least two fixtures, from any date or competition, to compare them.</p>}
    <RecentSubmissions />
  </div>;
}

function SelectedFixtures() {
  const selection = useDuplicateSelection();
  if (!selection.items.length) return <p className="mf-muted text-sm">No fixtures selected. Use “Mark as duplicate” on a fixture, or search below.</p>;
  return <div>
    <h3 className="text-sm font-semibold">Selected fixtures</h3>
    <ul className="space-y-1 text-sm">
      {selection.items.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2">
        <span>{item.label}</span><span className="mf-muted">{item.competition} · {formatWhen(item.kickoff_at)}</span>
        <code className="text-xs break-all">{item.id}</code>
        <button type="button" className="underline" onClick={() => selection.remove(item.id)}>Remove</button>
      </li>)}
    </ul>
    <button type="button" className="underline text-sm" onClick={selection.clear}>Clear selection</button>
  </div>;
}

function CandidateSearch() {
  const selection = useDuplicateSelection();
  const [query, setQuery] = useState({ q: "", competition: "", from: "", to: "" });
  const [state, setState] = useState<{ items: DuplicateListing[]; truncated: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const run = async (event: FormEvent) => {
    event.preventDefault();
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setBusy(true); setError(null);
    try {
      const found = await searchDuplicateCandidates(query, next.signal);
      if (!next.signal.aborted) setState(found);
    } catch (failure) {
      if (!next.signal.aborted) setError(failure instanceof Error ? failure.message : "Search failed");
    } finally {
      if (!next.signal.aborted) setBusy(false);
    }
  };
  const field = (key: keyof typeof query, label: string, type = "text") => <label className="flex flex-col text-xs">{label}
    <Input type={type} value={query[key]} onChange={(event) => setQuery({ ...query, [key]: event.target.value })} /></label>;
  return <form onSubmit={(event) => void run(event)} aria-label="Search fixtures to compare" className="space-y-2">
    <div className="grid gap-2 sm:grid-cols-4">
      {field("q", "Team, alias or fixture ID")}{field("competition", "Competition")}{field("from", "From", "date")}{field("to", "To", "date")}
    </div>
    <button type="submit" disabled={busy}>{busy ? "Searching…" : "Search fixtures"}</button>
    {error && <p role="alert" className="text-sm">{error}</p>}
    {state && <ul className="space-y-1 text-sm" aria-label="Search results">
      {state.items.length === 0 && <li className="mf-muted">No fixtures found.</li>}
      {state.items.map((item) => {
        const candidate = { id: item.fixture_id, label: `${item.home.name} vs ${item.away.name}`, kickoff_at: item.kickoff_at, competition: item.competition.name };
        return <li key={item.fixture_id} className="flex flex-wrap items-center gap-2">
          <button type="button" aria-pressed={selection.has(item.fixture_id)} onClick={() => selection.toggle(candidate)}>{selection.has(item.fixture_id) ? "Remove" : "Add"}</button>
          <span>{candidate.label}</span>
          <span className="mf-muted">{item.competition.name} · {formatWhen(item.kickoff_at)} · {item.status}{item.score ? ` ${item.score[0]}–${item.score[1]}` : ""}</span>
          <span className="mf-muted">{item.served ? "Shown" : item.resolution_status === "DUPLICATE_RESOLVED" ? "Merged into another fixture" : "Hidden"} · {item.providers.join(", ") || "no provider"}</span>
        </li>;
      })}
      {state.truncated && <li className="mf-muted">Showing the first 50 matches. Narrow the search.</li>}
    </ul>}
  </form>;
}

const PENDING_MERGE_KEY = "mf-duplicate-pending-merge";
type PendingMerge = { caseKey: string; requestId: string; runId: string; blockingReason: string };

function readPendingMerge(caseKey: string): PendingMerge | null {
  try {
    const parsed = JSON.parse(window.sessionStorage.getItem(PENDING_MERGE_KEY) ?? "null") as PendingMerge | null;
    return parsed && parsed.caseKey === caseKey && parsed.requestId && parsed.runId ? parsed : null;
  } catch { return null; }
}

function savePendingMerge(pending: PendingMerge | null) {
  try {
    if (pending) window.sessionStorage.setItem(PENDING_MERGE_KEY, JSON.stringify(pending));
    else window.sessionStorage.removeItem(PENDING_MERGE_KEY);
  } catch { /* Storage is optional. */ }
}

function Comparison() {
  const selection = useDuplicateSelection();
  const ids = useMemo(() => selection.items.map((item) => item.id), [selection.items]);
  const [preferred, setPreferred] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [outcome, setOutcome] = useState<DuplicateOutcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<PendingMerge | null>(null);
  const [requestId, setRequestId] = useState(() => crypto.randomUUID());
  // A merge, a reversal or a change of survivor needs a fresh comparison.
  const compare = useCallback(() => previewDuplicates(ids, preferred), [ids, preferred]);
  const preview = useResource(`duplicate:${ids.join(".")}:${preferred ?? ""}:${selection.changed}`, compare);
  const assessment: DuplicateAssessment | null = preview.data;
  const load = preview.retry;

  // Recover a queued merge after page refresh or reconnect.
  useEffect(() => {
    if (!assessment) return;
    let cancelled = false;
    const saved = readPendingMerge(assessment.case_key);
    queueMicrotask(() => {
      if (!cancelled && saved) setPending(saved);
    });
    return () => { cancelled = true; };
  }, [assessment]);

  useEffect(() => {
    if (!pending) return;
    const controller = new AbortController();
    const poll = async () => {
      while (!controller.signal.aborted) {
        try {
          const subs = await duplicateSubmissions({ request_id: pending.requestId }, controller.signal);
          if (subs.items.length > 0) {
            const settled = subs.items[0];
            savePendingMerge(null);
            setPending(null);
            setOutcome(settled);
            setRequestId(crypto.randomUUID());
            if (settled.status === "CONSOLIDATED") selection.notifyChanged();
            return;
          }
          const run = await getDuplicateSyncRun(pending.runId, controller.signal);
          if (run.status === "FAILED" || run.status === "CANCELLED") {
            savePendingMerge(null);
            setPending(null);
            setError(run.error_message || "The queued merge failed. Review the comparison and retry.");
            load();
            return;
          }
          if (run.blocking_reason && run.blocking_reason !== pending.blockingReason) {
            const updated = { ...pending, blockingReason: run.blocking_reason };
            savePendingMerge(updated);
            setPending(updated);
          }
        } catch {
          if (controller.signal.aborted) return;
        }
        await new Promise((resolve) => window.setTimeout(resolve, 1500));
      }
    };
    void poll();
    return () => controller.abort();
  }, [pending, selection, load]);

  const submit = async () => {
    if (!assessment || busy || pending) return;
    setBusy(true); setError(null);
    try {
      const result = await submitDuplicates(assessment, preferred, reason.trim(), requestId);
      if (result.status === "QUEUED" && result.run_id) {
        const next: PendingMerge = {
          caseKey: assessment.case_key,
          requestId,
          runId: result.run_id,
          blockingReason: result.blocking_reason ?? "Waiting for active background operation to clear.",
        };
        savePendingMerge(next);
        setPending(next);
        setOutcome(result);
        return;
      }
      setOutcome(result);
      setRequestId(crypto.randomUUID());
      if (result.status === "CONSOLIDATED") selection.notifyChanged();
    } catch (failure) {
      if (failure instanceof DuplicateRequestError && failure.status === 409) {
        setError("The fixtures changed since this comparison. It has been refreshed; review it and submit again.");
        load();
      } else if (failure instanceof DuplicateRequestError && (failure.code === "timeout" || failure.code === "network" || failure.status === 504)) {
        // Reconcile persisted state before permitting a retry so a committed merge is never re-submitted blindly.
        try {
          const check = await duplicateSubmissions({ request_id: requestId });
          if (check.items.length > 0) {
            const settled = check.items[0];
            setOutcome(settled);
            setRequestId(crypto.randomUUID());
            if (settled.status === "CONSOLIDATED") selection.notifyChanged();
            return;
          }
        } catch { /* Fall through to actionable error message. */ }
        setError("The merge did not confirm in time and no committed outcome was found yet. Refresh the comparison before retrying.");
      } else {
        setError(failure instanceof Error ? failure.message : "Submission failed");
      }
    } finally { setBusy(false); }
  };
  if (!assessment) return preview.error ? <p role="alert">{preview.error}</p> : <p className="mf-muted text-sm">Comparing fixtures…</p>;
  const verdict = assessment.status === "QUALIFIED" ? "Ready to merge" : assessment.status === "ALREADY_RESOLVED" ? "Already merged" : "Cannot be merged safely";
  return <div aria-label="Duplicate comparison" className="space-y-2">
    <h3 className="text-sm font-semibold">Comparison · <span data-testid="duplicate-verdict">{verdict}</span></h3>
    <ComparisonTable assessment={assessment} onSelectSurvivor={setPreferred} />
    <AssessmentNotices assessment={assessment} />
    {assessment.status === "QUALIFIED" && <div className="space-y-2">
      <label className="flex flex-col text-sm">Reason<textarea required maxLength={2000} value={reason} onChange={(event) => setReason(event.target.value)} className="border rounded p-1" /></label>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />These fixtures are the same real match</label>
      <button type="button" disabled={busy || pending !== null || !confirmed || !reason.trim()} onClick={() => void submit()}>{pending ? "Queued — waiting for lock…" : busy ? "Merging…" : "Merge duplicates"}</button>
    </div>}
    {pending && <p role="status" className="text-sm" data-testid="duplicate-queued">Merge queued (operation <code>{pending.runId}</code>): {pending.blockingReason} It will complete automatically when the blocker clears.</p>}
    {error && <p role="alert" className="text-sm">{error}</p>}
    {outcome && outcome.status !== "QUEUED" && <OutcomeView outcome={outcome} />}
  </div>;
}

function ComparisonTable({
  assessment,
  onSelectSurvivor,
}: {
  assessment: DuplicateAssessment;
  onSelectSurvivor: (fixtureId: string) => void;
}) {
  return (
    <div className="overflow-x-auto"><table className="text-xs">
      <thead><tr><th>Keep</th><th>Fixture</th><th>Competition</th><th>Kickoff</th><th>Status</th><th>Identity</th><th>Providers</th><th>Forecasts</th><th>External</th><th>History</th><th>Shown</th></tr></thead>
      <tbody>{assessment.members.map((member) => <tr key={member.fixture_id}>
        <td><input type="radio" name="survivor" aria-label={`Keep ${member.home} vs ${member.away}`} checked={assessment.survivor_id === member.fixture_id}
          onChange={() => onSelectSurvivor(member.fixture_id)} />{assessment.recommended_survivor_id === member.fixture_id && <span> recommended</span>}</td>
        <td>{member.home} vs {member.away}<br /><code className="break-all">{member.fixture_id}</code></td>
        <td>{member.competition}{member.round ? ` · ${member.round}` : ""}</td>
        <td>{formatWhen(member.kickoff_at)}</td>
        <td>{member.status}{member.score ? ` ${member.score[0]}–${member.score[1]}` : ""}</td>
        <td>{member.identity_status}{member.resolution_status ? ` · ${member.resolution_status}` : ""}</td>
        <td>{member.mappings.map((mapping) => `${mapping.provider} ${mapping.provider_match_id}`).join(", ") || "—"}</td>
        <td>{member.forecasts}</td><td>{member.external_prediction_ids.length}</td><td>{member.has_history ? "Yes" : "No"}</td><td>{member.served ? "Yes" : "No"}</td>
      </tr>)}</tbody>
    </table></div>
  );
}

function AssessmentNotices({ assessment }: { assessment: DuplicateAssessment }) {
  return (
    <>
      {assessment.recommendation_reasons && assessment.recommendation_reasons.length > 0 && (
        <p className="text-xs mf-muted" data-testid="duplicate-recommendation-reason">
          Recommended survivor reason: {assessment.recommendation_reasons.map(explainReason).join(", ")}.
        </p>
      )}
      {assessment.added_fixtures && assessment.added_fixtures.length > 0 && (
        <div data-testid="duplicate-added">
          <b className="text-sm">Added by MatchForge:</b>
          <ul className="text-sm list-disc pl-5">
            {assessment.added_fixtures.map((item) => <li key={item.fixture_id}><code>{item.fixture_id}</code> · {explainReason(item.reason)}</li>)}
          </ul>
        </div>
      )}
      {assessment.kickoff_proof && assessment.kickoff_proof.length > 0 && (
        <p className="text-sm">Same match confirmed: {assessment.kickoff_proof.map(explainReason).join("; ")}</p>
      )}
      {assessment.kickoff && assessment.kickoff.differs && <KickoffView kickoff={assessment.kickoff} />}
      {assessment.alias_candidates && assessment.alias_candidates.length > 0 && (
        <p className="text-sm">Team names sent to team review instead of stored as aliases: {assessment.alias_candidates.map((entry) => entry.name).join(", ")}</p>
      )}
      {assessment.blockers.length > 0 && (
        <div role="alert">
          <b className="text-sm">Blocked:</b>
          <ul className="text-sm list-disc pl-5">{assessment.blockers.map((code) => <li key={code}>{explainReason(code)}</li>)}</ul>
        </div>
      )}
      {assessment.warnings.length > 0 && (
        <div>
          <b className="text-sm">Check before confirming:</b>
          <ul className="text-sm list-disc pl-5">{assessment.warnings.map((code) => <li key={code}>{explainReason(code)}</li>)}</ul>
        </div>
      )}
    </>
  );
}

function KickoffView({ kickoff }: { kickoff: KickoffDecision }) {
  return <div className="text-sm" data-testid="duplicate-kickoff">
    <p><b>Kickoff:</b>{" "}
      {kickoff.status === "INCONCLUSIVE"
        ? <>unresolved ({explainReason(kickoff.authority)}); the surviving fixture keeps {formatWhen(kickoff.survivor_kickoff_at)} and the kickoff is tracked for review.</>
        : kickoff.status === "CONFIRMED"
          ? <>{formatWhen(kickoff.survivor_kickoff_at)} is confirmed by {explainReason(kickoff.authority)}.</>
          : <>corrected from {formatWhen(kickoff.survivor_kickoff_at)} to {formatWhen(kickoff.recommended_kickoff_at ?? "")} by {explainReason(kickoff.authority)}{kickoff.supported_by.length > 0 && <>, corroborated by {kickoff.supported_by.join(", ")}</>}.</>}</p>
    <ul className="list-disc pl-5">{kickoff.evidence.map((item) => <li key={`${item.provider}:${item.native}`}>
      {item.provider} {item.native}: {formatWhen(item.kickoff_at)} · {explainReason(item.assessment)}</li>)}</ul>
  </div>;
}

function OutcomeView({ outcome }: { outcome: DuplicateOutcome }) {
  return <div role="status" className="rounded border border-mf-line p-2 text-sm" data-testid="duplicate-outcome">
    <p><b>{outcome.status === "CONSOLIDATED" ? "Merged" : outcome.status === "BLOCKED" ? "Not merged" : outcome.status === "REVERSED" ? "Reversed" : "Already merged"}</b>
      {outcome.survivor_id && <> · kept <code>{outcome.survivor_id}</code></>}</p>
    {outcome.hidden_fixture_ids && outcome.hidden_fixture_ids.length > 0 && <p>Merged into it: {outcome.hidden_fixture_ids.map((id) => <code key={id} className="mr-1">{id}</code>)}</p>}
    {outcome.preserved && <p>Kept with the surviving fixture: {outcome.preserved.forecasts} forecasts, {outcome.preserved.external_predictions} external predictions, {outcome.preserved.provider_mappings} provider mappings.</p>}
    {outcome.aliases && outcome.aliases.length > 0 && <p>Stored team aliases: {outcome.aliases.map((alias) => alias.name).join(", ")}</p>}
    {outcome.alias_candidates && outcome.alias_candidates.length > 0 && <p>Sent to team review: {outcome.alias_candidates.map((entry) => entry.refusal ? `${entry.name} (${explainReason(entry.refusal)})` : entry.name).join(", ")}</p>}
    {outcome.cleanup && outcome.cleanup.length > 0 && <p>Closed in governed cleanup: {outcome.cleanup.filter((entry) => entry.status === "TERMINAL_REJECTED").length} of {outcome.cleanup.length} merged records{retainedCount(outcome) > 0 && <>; {retainedCount(outcome)} kept for now because published predictions or evidence still refer to them</>}.</p>}
    {outcome.reopened_cleanup && outcome.reopened_cleanup.length > 0 && <p>Removed from cleanup: {outcome.reopened_cleanup.length} records.</p>}
    {outcome.kickoff_correction && <p data-testid="duplicate-kickoff-correction">{outcome.kickoff_correction.status === "APPLIED"
      ? outcome.kickoff_correction.kickoff_at === outcome.kickoff_correction.prior_kickoff_at
        ? <>Kickoff {formatWhen(outcome.kickoff_correction.prior_kickoff_at)} confirmed.</>
        : <>Kickoff corrected from {formatWhen(outcome.kickoff_correction.prior_kickoff_at)} to {formatWhen(outcome.kickoff_correction.kickoff_at ?? "")}.</>
      : <>Kickoff unresolved: {formatWhen(outcome.kickoff_correction.prior_kickoff_at)} kept and tracked for review.</>}</p>}
    {outcome.restored_kickoff?.restored_kickoff_at && <p>Kickoff restored to {formatWhen(outcome.restored_kickoff.restored_kickoff_at)}.</p>}
    {outcome.verification && <p>Verification: {outcome.verification.status}</p>}
    {outcome.blockers && outcome.blockers.length > 0 && <ul className="list-disc pl-5">{outcome.blockers.map((code) => <li key={code}>{explainReason(code)}</li>)}</ul>}
    {outcome.status === "BLOCKED" && <p>The fixtures stay visible. The report is recorded in the Resolution Center history.</p>}
  </div>;
}

function retainedCount(outcome: DuplicateOutcome) {
  return (outcome.cleanup ?? []).filter((entry) => entry.retention?.startsWith("RETAINED")).length;
}

export function OwnerUnlock({ onUnlocked, label = "Unlock and merge" }: { onUnlocked: () => void; label?: string }) {
  const [credential, setCredential] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const unlock = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !credential) return;
    setBusy(true);
    setError(null);
    try {
      const response = await fetch("/admin/api/owner-session", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ credential }) }).catch(() => null);
      const body = await response?.json().catch(() => ({}));
      if (!response?.ok) { setError(typeof body?.error === "string" ? body.error : "Owner actions could not be unlocked"); return; }
      setCredential("");
      onUnlocked();
    } finally {
      setBusy(false);
    }
  };
  return <form onSubmit={(event) => void unlock(event)} className="flex flex-wrap items-end gap-2 text-sm" aria-label="Unlock owner actions">
    <label className="flex flex-col">Owner credential<Input type="password" autoComplete="current-password" value={credential} disabled={busy} onChange={(event) => setCredential(event.target.value)} /></label>
    <button type="submit" disabled={busy || !credential}>{busy ? "Unlocking…" : label}</button>
    {error && <p role="alert">{error}</p>}
  </form>;
}

function RecentSubmissions() {
  const selection = useDuplicateSelection();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<DuplicateOutcome | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const list = useCallback((signal: AbortSignal) => duplicateSubmissions({}, signal), []);
  const recent = useResource(`duplicate-reports:${selection.changed}`, list);
  const items: DuplicateSubmission[] | null = recent.data?.items ?? null;
  const reverse = async (item: DuplicateSubmission) => {
    if (busyId !== null) return;
    const reason = window.prompt("Why should this merge be reversed?");
    if (!reason?.trim()) return;
    setBusyId(item.request_id);
    setError(null);
    try {
      setNotice(await reverseDuplicates(item.request_id, reason.trim(), crypto.randomUUID()));
      selection.notifyChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Reversal failed");
    } finally {
      setBusyId(null);
    }
  };
  return <div>
    <h3 className="text-sm font-semibold">Recent duplicate reports</h3>
    {(error ?? recent.error) && <p role="alert" className="text-sm">{error ?? recent.error}</p>}
    {notice && <OutcomeView outcome={notice} />}
    {items && items.length === 0 && <p className="mf-muted text-sm">No duplicate reports yet.</p>}
    {items && <ul className="space-y-1 text-sm">{items.map((item) => <li key={item.request_id}>
      <b>{item.status}</b> · {formatWhen(item.recorded_at)} · {item.reason}
      {item.survivor_id && <> · kept <code>{item.survivor_id}</code></>}
      {item.blockers && item.blockers.length > 0 && <> · {item.blockers.map(explainReason).join("; ")}</>}
      {item.status === "CONSOLIDATED" && item.action === "RESOLVE_DUPLICATE" && <button type="button" className="underline ml-2" disabled={busyId !== null} onClick={() => void reverse(item)}>{busyId === item.request_id ? "Reversing…" : "Reverse"}</button>}
    </li>)}</ul>}
  </div>;
}
