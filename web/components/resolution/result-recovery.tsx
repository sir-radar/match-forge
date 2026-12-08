"use client";

import { useState } from "react";
import { failureFromException, type AdminFailure } from "@/lib/admin-errors";
import type { SyncRun } from "@/lib/contracts";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { resolutionApi, type CaseItem } from "@/lib/resolution";
import { plainLabel } from "@/lib/resolution-url";
import { SectionFailure } from "@/components/resolution/section-state";

// Recovery runs through the existing RESULT_RECOVERY worker for one fixture.
// The outcome is read from the run's verified summary, never inferred from a
// finished request. There is no event stream yet, so progress is checked on demand.
const OUTCOMES: Record<string, string> = {
  RECOVERED: "Recovered and verified", CORRECTED: "Corrected and verified", VERIFIED_UNCHANGED: "Checked; the recorded result is correct",
  NOT_RETURNED: "No records returned", NOT_YET_PUBLISHED: "Not published by the provider yet", SCORE_BASIS_UNAVAILABLE: "Provider does not state whether the score is after 90 minutes",
  IDENTITY_UNRESOLVED: "Identity not verified for this provider", RESULT_CONFLICT: "Providers report conflicting results", QUALIFICATION_FAILED: "Evidence available but did not qualify",
  PROVIDER_UNAVAILABLE: "Provider request failed; will retry", PROVIDER_RATE_LIMITED: "Rate limited; waiting for the next window",
};

function providerOutcome(state: { outcome?: string; detail?: string; next_check_at?: string }) {
  const outsideWindow = state.outcome === "PROVIDER_UNAVAILABLE" && state.detail?.startsWith("OUTSIDE_PROVIDER_DATE_WINDOW");
  const outcome = outsideWindow ? "Outside the provider’s date window" : OUTCOMES[state.outcome ?? ""] ?? plainLabel(state.outcome ?? "");
  const next = Date.parse(state.next_check_at ?? "");
  return Number.isFinite(next) ? `${outcome} · next check ${new Date(next).toLocaleString("en-GB", { timeZone: DISPLAY_TIME_ZONE })}` : outcome;
}

export function ResultRecovery({ item }: { item: CaseItem }) {
  const [run, setRun] = useState<SyncRun>();
  const [failure, setFailure] = useState<AdminFailure>();
  const [busy, setBusy] = useState(false);
  const fixture = String(item.fixture_id ?? "");
  const providers = (item.detail ?? {}) as Record<string, { outcome?: string; next_check_at?: string; detail?: string }>;
  const postponed = item.status === "AWAITING_RESCHEDULE";
  const recoverable = !postponed && item.identity_status === "VERIFIED" && item.routed === true && !item.in_progress;
  const act = async (work: () => Promise<SyncRun>) => {
    setBusy(true); setFailure(undefined);
    try { setRun(await work()); } catch (error) { setFailure(failureFromException(error)); } finally { setBusy(false); }
  };
  const outcome = run?.summary?.request_outcome;
  return <div className="grid gap-3 py-2">
    <p>{item.problem}</p>
    <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[max-content_1fr]">
      <dt className="mf-muted">Fixture status</dt><dd>{plainLabel(String(item.fixture_status))}</dd>
      <dt className="mf-muted">Identity</dt><dd>{plainLabel(String(item.identity_status))}</dd>
      <dt className="mf-muted">Authorized providers</dt><dd>{(item.providers as string[] | undefined)?.join(", ") || "None covers this fixture"}</dd>
      {Object.entries(providers).map(([provider, state]) => <div key={provider} className="contents"><dt className="mf-muted">{provider}</dt><dd>{providerOutcome(state)}</dd></div>)}
    </dl>
    {!recoverable && !postponed && <p className="mf-notice">{item.identity_status !== "VERIFIED" ? "Verify the fixture identity first; results are never attached to an unverified fixture." : item.in_progress ? "A recovery run for this fixture is already in progress." : "No exact provider route is available for a manual check."}</p>}
    {recoverable && !run && <div className="flex flex-wrap gap-2 items-center">
      <button type="button" className="mf-button mf-button-primary" disabled={busy} onClick={() => void act(() => resolutionApi.recoverResult(fixture))}>{busy ? "Starting…" : "Recover this result"}</button>
      <span className="mf-muted text-sm">Retained evidence is reused first; provider limits, windows and cooldowns are respected.</span>
    </div>}
    {run && <div role="status" className="mf-notice">
      <strong>Recovery run {plainLabel(run.status)}</strong>
      {typeof outcome === "string" && <p>Outcome: {outcome.split(",").map((code) => OUTCOMES[code] ?? plainLabel(code)).join("; ")}</p>}
      {run.status === "SUCCEEDED" && outcome === undefined && <p>Finished without a fixture outcome; recheck this list.</p>}
      {run.error_message && <p>{run.error_message}</p>}
      {(run.status === "QUEUED" || run.status === "RUNNING") && <button type="button" className="mf-button" disabled={busy} onClick={() => void act(() => resolutionApi.run(run.run_id))}>Check progress</button>}
    </div>}
    {failure && <SectionFailure failure={failure} what="Result recovery" />}
  </div>;
}
