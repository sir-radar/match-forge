"use client";

import { useMatchdayRun, type MatchdayWatch } from "@/hooks/use-matchday-run";
import { IconActionButton } from "@/components/icon-action-button";
import { CLEAN_SUCCESS_EXPIRE_MS, OperationFeedbackNotice, type FeedbackTone } from "@/components/operation-feedback";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import {
  type FixtureDateCorrection, explainDateReason, fixtureDateCorrection,
  fixtureDateCorrectionFinished, fixtureDateCorrectionMessage, startFixtureDateCorrection,
} from "@/lib/fixture-date-correction";

const POLL_MS = 1000;
const WATCH_MS = 10 * 60_000;
const STORAGE_KEY = "mf-fixture-date-correction";

type Watch = MatchdayWatch<FixtureDateCorrection>;

const RUN_ACTIONS = {
  storageKey: STORAGE_KEY, pollMs: POLL_MS, watchMs: WATCH_MS,
  errorMessage: "Fixture date correction failed.",
  start: startFixtureDateCorrection, poll: fixtureDateCorrection, isFinished: fixtureDateCorrectionFinished,
};

export type FixtureDateCorrectionControl = {
  date: string;
  running: boolean;
  message: string;
  feedbackKey: string | null;
  tone: FeedbackTone;
  autoExpireMs?: number;
  watch: Watch | null;
  start: () => void;
};

// Verifies and relocates conclusively wrong-dated fixtures for the entire selected
// matchday using the authenticated Admin session. Source and destination matchdays
// update via committed live events, and the current day reloads on completion.
export function useFixtureDateCorrection(date: string, onFinished: (dates: string[]) => void): FixtureDateCorrectionControl {
  const { watch: shown, running, start } = useMatchdayRun(date, onFinished, RUN_ACTIONS);
  const state = shown?.state ?? null;
  const message = state === null ? ""
    : state.kind === "starting" ? "Correcting fixture dates…"
    : state.kind === "error" ? state.message
    : state.kind === "watch_timeout" ? "Fixture date correction is still running in the background. Click Correct Fixture Dates to check progress."
    : fixtureDateCorrectionMessage(state.run);
  const feedbackKey = state === null ? null
    : state.kind === "starting" ? `date-correction:${date}:starting`
    : state.kind === "error" ? `date-correction:${date}:error:${state.seq}`
    : state.kind === "watch_timeout" ? `date-correction:${state.run.run_id}:timeout`
    : `date-correction:${state.run.run_id}:${state.run.status}:${state.run.result?.relocated ?? 0}`;
  const isError = state?.kind === "error" || (state?.kind === "finished" && state.run.status !== "SUCCEEDED");
  const hasUnresolved = state?.kind === "finished" && Boolean(state.run.result?.unresolved_cases.length || Object.keys(state.run.result?.provider_errors ?? {}).length);
  const tone: FeedbackTone = isError ? "error" : state?.kind === "finished" ? (hasUnresolved ? "warning" : "success") : "info";
  const autoExpireMs = state?.kind === "finished" && state.run.status === "SUCCEEDED" && !hasUnresolved ? CLEAN_SUCCESS_EXPIRE_MS : undefined;
  return { date, running, message, feedbackKey, tone, autoExpireMs, watch: shown, start };
}

export function CorrectFixtureDatesButton({ control }: { control: FixtureDateCorrectionControl }) {
  const label = "Identify and relocate incorrectly dated fixtures on this matchday";
  const tooltip = control.running ? "Correcting fixture dates…" : "Correct Fixture Dates";
  return (
    <IconActionButton
      icon="calendar-check"
      label={label}
      tooltip={tooltip}
      spinning={control.running}
      busy={control.running}
      onClick={control.start}
      className="score-refresh"
      tone="primary"
      testId="correct-fixture-dates"
    />
  );
}

const when = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: DISPLAY_TIME_ZONE });

export function CorrectFixtureDatesStatus({ control }: { control: FixtureDateCorrectionControl }) {
  const watch = control.watch;
  if (!watch) return null;
  const run = watch.state.kind === "watching" || watch.state.kind === "finished" || watch.state.kind === "watch_timeout" ? watch.state.run : null;
  const result = run?.result;
  const relocations = result?.relocations ?? [];
  const unresolved = result?.unresolved_cases ?? [];
  const providerErrors = Object.entries(result?.provider_errors ?? {});
  return (
    <OperationFeedbackNotice
      operationKey={control.feedbackKey}
      tone={control.tone}
      autoExpireMs={control.autoExpireMs}
      className="score-refresh-status"
      testId="fixture-date-correction-status"
    >
      <p>{control.message}</p>
      {relocations.length > 0 && <details open={relocations.length <= 5}>
        <summary>{relocations.length} {relocations.length === 1 ? "fixture" : "fixtures"} relocated or consolidated</summary>
        <ul className="text-xs">
          {relocations.map((item) => <li key={`${item.fixture_id}-${item.new_kickoff_at}`} className="my-1">
            <strong>{item.action === "CONSOLIDATED" ? "Consolidated" : "Relocated"}: </strong>
            {item.home} vs {item.away} · {item.competition} · {item.old_matchday} ({when.format(new Date(item.old_kickoff_at))}) → {item.new_matchday} ({when.format(new Date(item.new_kickoff_at))}) · {item.authority}
          </li>)}
        </ul>
      </details>}
      {unresolved.length > 0 && <details open={unresolved.length <= 5}>
        <summary>{unresolved.length} unresolved {unresolved.length === 1 ? "case" : "cases"}: {result?.owner_intervention_required ?? 0} need owner review, {result?.awaiting_evidence ?? 0} awaiting evidence (rechecked automatically)</summary>
        <ul className="text-xs">
          {unresolved.map((item) => <li key={`${item.fixture_id}-${item.reason}`} className="my-1">
            <strong>{item.disposition === "OWNER_DECISION" ? "Needs owner review" : "Awaiting evidence"}: </strong>
            {item.home} vs {item.away} · {item.competition} · {when.format(new Date(item.kickoff_at))}
            <div className="mf-muted">{explainDateReason(item.reason)}</div>
          </li>)}
        </ul>
      </details>}
      {providerErrors.length > 0 && <p className="text-xs mf-muted">Partial provider refresh issues: {providerErrors.map(([provider, detail]) => `${provider} (${detail})`).join("; ")}</p>}
    </OperationFeedbackNotice>
  );
}
