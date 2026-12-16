"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { waitForPoll } from "@/lib/poll-wait";
import { api } from "@/lib/api";
import { displayDay } from "@/lib/display-date";
import { IconActionButton } from "@/components/icon-action-button";
import { CLEAN_SUCCESS_EXPIRE_MS, OperationFeedbackNotice, type FeedbackTone } from "@/components/operation-feedback";
import { buildScoreRefreshRepairFailureNotification, reportOperationalNotification } from "@/lib/operational-notifications";
import {
  NO_AWAITING_RESULTS_MESSAGE, type ScoreRefresh, SCORE_REFRESH_DESCRIPTION, readStoredScoreRefresh, scoreRefreshFinished,
  scoreRefreshHasWarnings, scoreRefreshMessage, scoreRefreshPollDelay, scoreRefreshProgressMessage,
  scoreRefreshScopeKey, writeStoredScoreRefresh,
} from "@/lib/score-refresh";

// The page stops watching after this; the refresh itself continues on the server,
// and returning to the day rejoins it.
const WATCH_MS = 10 * 60_000;

type WatchState =
  | { kind: "starting" }
  | { kind: "watching"; refresh: ScoreRefresh }
  | { kind: "finished"; refresh: ScoreRefresh }
  | { kind: "empty"; seq: number }
  | { kind: "watch_timeout"; refresh: ScoreRefresh }
  | { kind: "error"; message: string; seq: number };

type Watch = { date: string; state: WatchState };

export type ScoreRefreshControl = {
  date: string;
  future: boolean;
  running: boolean;
  message: string;
  feedbackKey: string | null;
  tone: FeedbackTone;
  autoExpireMs?: number;
  start: () => void;
};

export function scoreRefreshDateLabel(date: string): string {
  const parsed = new Date(`${date}T12:00:00Z`);
  return Number.isNaN(parsed.getTime()) ? date : parsed.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

// Refreshes the scores of fixtures currently classified under Awaiting Results for
// the selected matchday. Changing the day abandons the watch (never the refresh);
// returning to the day, or reloading, rejoins a refresh still running instead of
// starting another.
export function useScoreRefresh(
  date: string,
  onFinished: () => void,
  awaitingFixtureIds?: string[],
  fixtureNames?: Record<string, string>,
): ScoreRefreshControl {
  const [watch, setWatch] = useState<Watch | null>(null);
  const errorSeq = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; }, [onFinished]);

  const follow = useCallback((begin: (signal: AbortSignal) => Promise<ScoreRefresh | null>, rejoin: boolean) => {
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    const key = scoreRefreshScopeKey(date);
    const update = (state: WatchState) => { if (!current.signal.aborted) setWatch({ date, state }); };
    if (!rejoin) update({ kind: "starting" });
    void (async () => {
      try {
        let refresh = await begin(current.signal);
        if (refresh === null || current.signal.aborted) return;
        if (scoreRefreshFinished(refresh)) {
          writeStoredScoreRefresh(key, null);
          const notification = buildScoreRefreshRepairFailureNotification(refresh);
          if (notification) reportOperationalNotification(notification);
          if (rejoin) return;
          update({ kind: "finished", refresh });
          if (!current.signal.aborted) finished.current();
          return;
        }
        writeStoredScoreRefresh(key, refresh.run_id);
        update({ kind: "watching", refresh });
        const deadline = Date.now() + WATCH_MS;
        for (let attempt = 0; !scoreRefreshFinished(refresh) && Date.now() < deadline && !current.signal.aborted; attempt += 1) {
          await waitForPoll(scoreRefreshPollDelay(attempt), current.signal);
          if (current.signal.aborted) return;
          refresh = await api.scoreRefresh(refresh.run_id, current.signal);
          if (scoreRefreshFinished(refresh)) {
            writeStoredScoreRefresh(key, null);
            const notification = buildScoreRefreshRepairFailureNotification(refresh);
            if (notification) reportOperationalNotification(notification);
            update({ kind: "finished", refresh });
            if (!current.signal.aborted) finished.current();
            return;
          }
          update({ kind: "watching", refresh });
        }
        if (!current.signal.aborted && !scoreRefreshFinished(refresh)) update({ kind: "watch_timeout", refresh });
      } catch (error) {
        if (current.signal.aborted || rejoin) return;
        errorSeq.current += 1;
        update({ kind: "error", message: error instanceof Error ? error.message : "Score refresh failed.", seq: errorSeq.current });
      }
    })();
  }, [date]);

  // Rejoin this day's running refresh: the one this browser started, else any the server reports.
  useEffect(() => {
    if (date > displayDay()) return () => controller.current?.abort();
    const stored = readStoredScoreRefresh(scoreRefreshScopeKey(date));
    follow((signal) => stored ? api.scoreRefresh(stored, signal) : api.activeScoreRefresh(date, signal), true);
    return () => controller.current?.abort();
  }, [date, follow]);

  const start = useCallback(() => {
    if (awaitingFixtureIds !== undefined && awaitingFixtureIds.length === 0) {
      controller.current?.abort();
      errorSeq.current += 1;
      setWatch({ date, state: { kind: "empty", seq: errorSeq.current } });
      return;
    }
    follow((signal) => api.startScoreRefresh(date, signal, undefined, awaitingFixtureIds), false);
  }, [awaitingFixtureIds, date, follow]);

  const shown = watch?.date === date ? watch.state : null;
  const running = shown !== null && (shown.kind === "starting" || shown.kind === "watching");
  const scope = { date };
  const message = shown === null ? ""
    : shown.kind === "starting" ? scoreRefreshProgressMessage(null, scope, scoreRefreshDateLabel).replace(" · queued", "…")
    : shown.kind === "watching" ? scoreRefreshProgressMessage(shown.refresh, scope, scoreRefreshDateLabel)
    : shown.kind === "empty" ? NO_AWAITING_RESULTS_MESSAGE
    : shown.kind === "error" ? shown.message
    : shown.kind === "watch_timeout" ? "Score refresh is still running in the background. Return to this day or click Refresh Score to check progress."
    : scoreRefreshMessage(shown.refresh, fixtureNames);
  const feedbackKey = shown === null ? null
    : shown.kind === "starting" ? `score-refresh:${date}:starting`
    : shown.kind === "empty" ? `score-refresh:${date}:empty:${shown.seq}`
    : shown.kind === "error" ? `score-refresh:${date}:error:${shown.seq}`
    : shown.kind === "watch_timeout" ? `score-refresh:${shown.refresh.run_id}:timeout`
    : shown.kind === "watching" ? `score-refresh:${shown.refresh.run_id}:watching`
    : `score-refresh:${shown.refresh.run_id}:${shown.refresh.status}:${shown.refresh.recovered ?? 0}`;
  const isError = shown?.kind === "error" || (shown?.kind === "finished" && (shown.refresh.status !== "SUCCEEDED" || shown.refresh.result?.outcome === "FAILED"));
  const hasWarnings = shown?.kind === "finished" && scoreRefreshHasWarnings(shown.refresh);
  const tone: FeedbackTone = isError ? "error" : shown?.kind === "finished" ? (hasWarnings ? "warning" : "success") : "info";
  const autoExpireMs = (shown?.kind === "empty" || (shown?.kind === "finished" && !isError && !hasWarnings)) ? CLEAN_SUCCESS_EXPIRE_MS : undefined;
  return { date, future: date > displayDay(), running, message, feedbackKey, tone, autoExpireMs, start };
}

export function ScoreRefreshButton({ control }: { control: ScoreRefreshControl }) {
  const label = control.future ? "No scores to refresh for a future day" : "Refresh all scores";
  const tooltip = control.future ? label : `Refresh all scores for every competition on this day. ${SCORE_REFRESH_DESCRIPTION}`;
  return (
    <IconActionButton
      icon="refresh"
      label={label}
      tooltip={tooltip}
      spinning={control.running}
      disabled={control.future}
      busy={control.running}
      onClick={control.start}
      className="score-refresh"
      tone="primary"
      testId="refresh-all-scores"
    />
  );
}

export function ScoreRefreshStatus({ control }: { control: ScoreRefreshControl }) {
  if (!control.message) return null;
  return (
    <OperationFeedbackNotice
      operationKey={control.feedbackKey}
      tone={control.tone}
      autoExpireMs={control.autoExpireMs}
      className="score-refresh-status"
    >
      <p>{control.message}</p>
    </OperationFeedbackNotice>
  );
}
