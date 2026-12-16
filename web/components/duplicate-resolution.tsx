"use client";

import { useMatchdayRun, type MatchdayWatch } from "@/hooks/use-matchday-run";
import { IconActionButton } from "@/components/icon-action-button";
import { CLEAN_SUCCESS_EXPIRE_MS, OperationFeedbackNotice, type FeedbackTone } from "@/components/operation-feedback";
import { useDuplicateSelection } from "@/components/fixture-duplicates";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { explainReason } from "@/lib/fixture-duplicates";
import {
  type DuplicateResolution, duplicateResolution, duplicateResolutionFinished,
  duplicateResolutionMessage, startDuplicateResolution,
} from "@/lib/duplicate-resolution";

const POLL_MS = 1000;
const WATCH_MS = 10 * 60_000;
// The run of each day survives navigation and reloads, so a return rejoins it.
const STORAGE_KEY = "mf-duplicate-resolution";

type Watch = MatchdayWatch<DuplicateResolution>;

const RUN_ACTIONS = {
  storageKey: STORAGE_KEY, pollMs: POLL_MS, watchMs: WATCH_MS,
  errorMessage: "Duplicate resolution failed.",
  start: startDuplicateResolution, poll: duplicateResolution, isFinished: duplicateResolutionFinished,
};

export type DuplicateResolutionControl = {
  date: string;
  running: boolean;
  message: string;
  feedbackKey: string | null;
  tone: FeedbackTone;
  autoExpireMs?: number;
  watch: Watch | null;
  start: () => void;
};

// Resolves every safely identifiable duplicate of the selected matchday in one click
// using the authenticated Admin session. Corrected fixtures arrive through the
// fixture-day events; when the run ends the page reloads the day.
export function useDuplicateResolution(date: string, onFinished: (dates: string[]) => void): DuplicateResolutionControl {
  const { watch: shown, running, start } = useMatchdayRun(date, onFinished, RUN_ACTIONS);
  const state = shown?.state ?? null;
  const message = state === null ? ""
    : state.kind === "starting" ? "Resolving duplicates…"
    : state.kind === "error" ? state.message
    : state.kind === "watch_timeout" ? "Duplicate resolution is still running in the background. Click Resolve Duplicates to check progress."
    : duplicateResolutionMessage(state.run);
  const feedbackKey = state === null ? null
    : state.kind === "starting" ? `duplicate-resolution:${date}:starting`
    : state.kind === "error" ? `duplicate-resolution:${date}:error:${state.seq}`
    : state.kind === "watch_timeout" ? `duplicate-resolution:${state.run.run_id}:timeout`
    : `duplicate-resolution:${state.run.run_id}:${state.run.status}:${state.run.result?.resolved ?? 0}`;
  const isError = state?.kind === "error" || (state?.kind === "finished" && state.run.status !== "SUCCEEDED");
  const hasRemaining = state?.kind === "finished" && Boolean(state.run.result?.remaining.length || state.run.result?.cluster_errors.length);
  const tone: FeedbackTone = isError ? "error" : state?.kind === "finished" ? (hasRemaining ? "warning" : "success") : "info";
  const autoExpireMs = state?.kind === "finished" && state.run.status === "SUCCEEDED" && !hasRemaining ? CLEAN_SUCCESS_EXPIRE_MS : undefined;
  return { date, running, message, feedbackKey, tone, autoExpireMs, watch: shown, start };
}

export function DuplicateResolutionButton({ control }: { control: DuplicateResolutionControl }) {
  const label = "Resolve every safely identifiable duplicate on this day";
  const tooltip = control.running ? "Resolving duplicates…" : "Resolve Duplicates";
  return (
    <IconActionButton
      icon="git-merge"
      label={label}
      tooltip={tooltip}
      spinning={control.running}
      busy={control.running}
      onClick={control.start}
      className="score-refresh"
      tone="primary"
      testId="resolve-duplicates"
    />
  );
}

const when = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: DISPLAY_TIME_ZONE });

// What the run changed and every conflict it left, each one ready for Mark as Duplicate.
export function DuplicateResolutionStatus({ control }: { control: DuplicateResolutionControl }) {
  const selection = useDuplicateSelection();
  const watch = control.watch;
  if (!watch) return null;
  const run = watch.state.kind === "watching" || watch.state.kind === "finished" || watch.state.kind === "watch_timeout" ? watch.state.run : null;
  const remaining = run?.result?.remaining ?? [];
  return (
    <OperationFeedbackNotice
      operationKey={control.feedbackKey}
      tone={control.tone}
      autoExpireMs={control.autoExpireMs}
      className="score-refresh-status"
      testId="duplicate-resolution-status"
    >
      <p>{control.message}</p>
      {remaining.length > 0 && <details open={remaining.length <= 5}>
        <summary>{remaining.length} {remaining.length === 1 ? "conflict" : "conflicts"} left: {remaining.filter((c) => c.disposition === "OWNER_DECISION").length} need your decision, the rest await evidence and are rechecked automatically</summary>
        <ul className="text-xs">
          {remaining.map((conflict) => <li key={conflict.fixture_ids.join(",")} className="my-1">
            <strong>{conflict.disposition === "OWNER_DECISION" ? "Needs your decision" : "Awaiting evidence"}: </strong>
            {conflict.fixtures.map((f) => `${f.home} vs ${f.away} · ${f.competition} · ${when.format(new Date(f.kickoff_at))}`).join("  |  ")}
            <div className="mf-muted">{[conflict.refusal && !conflict.blockers.length ? conflict.refusal : null, ...conflict.blockers].filter(Boolean).map((code) => explainReason(String(code))).join("; ")}</div>
            <button type="button" className="mark-duplicate" onClick={() => {
              selection.replace(conflict.fixtures.map((f) => ({ id: f.fixture_id, label: `${f.home} vs ${f.away}`, kickoff_at: f.kickoff_at, competition: f.competition })));
              selection.setOpen(true);
            }}>Review in Mark as Duplicate</button>
          </li>)}
        </ul>
      </details>}
    </OperationFeedbackNotice>
  );
}
