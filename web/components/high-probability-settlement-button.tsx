"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { waitForPoll } from "@/lib/poll-wait";
import { api } from "@/lib/api";
import type { HighProbabilitySettlementRun } from "@/lib/contracts";
import { Icon } from "@/components/icon";
import { CLEAN_SUCCESS_EXPIRE_MS, OperationFeedbackNotice, type FeedbackTone } from "@/components/operation-feedback";

const WATCH_MS = 10 * 60_000;

type WatchState =
  | { kind: "starting" }
  | { kind: "watching"; run: HighProbabilitySettlementRun }
  | { kind: "finished"; run: HighProbabilitySettlementRun }
  | { kind: "watch_timeout"; run: HighProbabilitySettlementRun }
  | { kind: "error"; message: string; seq: number };

export type HighProbabilitySettlementControl = {
  running: boolean;
  message: string;
  feedbackKey: string | null;
  tone: FeedbackTone;
  autoExpireMs?: number;
  start: () => void;
};

function runFinished(run: HighProbabilitySettlementRun): boolean {
  return run.status === "SUCCEEDED" || run.status === "FAILED" || run.status === "CANCELLED";
}

function formatCompletionMessage(run: HighProbabilitySettlementRun): string {
  if (run.status === "FAILED") {
    return run.error || "High-probability prediction settlement failed.";
  }
  if (run.status === "CANCELLED") {
    return "High-probability prediction settlement was cancelled.";
  }
  const s = run.summary;
  if (!s) {
    return "High-probability prediction settlement completed.";
  }
  if (s.fixtures_scanned === 0) {
    return "All eligible finished fixtures are already settled.";
  }
  const parts = [
    `Processed ${s.fixtures_scanned} ${s.fixtures_scanned === 1 ? "fixture" : "fixtures"}`,
    `${s.fixtures_settled} settled (${s.predictions_settled} ${s.predictions_settled === 1 ? "prediction" : "predictions"}: ${s.predictions_won} won, ${s.predictions_lost} lost${s.predictions_void > 0 ? `, ${s.predictions_void} void` : ""})`,
  ];
  if (s.fixtures_pending > 0) {
    parts.push(`${s.fixtures_pending} awaiting verified 90m score`);
  }
  if (s.fixtures_failed > 0) {
    parts.push(`${s.fixtures_failed} failed`);
  }
  if (s.failed_fixtures && s.failed_fixtures.length > 0) {
    const sample = s.failed_fixtures.slice(0, 3).map((f) => `${f.label} (${f.reason})`).join(", ");
    const extra = s.failed_fixtures.length > 3 ? ` +${s.failed_fixtures.length - 3} more` : "";
    parts.push(`Unresolved: ${sample}${extra}`);
  }
  return `${parts.join(" · ")}.`;
}

export function useHighProbabilitySettlement(onFinished: () => void): HighProbabilitySettlementControl {
  const [state, setState] = useState<WatchState | null>(null);
  const errorSeq = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => {
    finished.current = onFinished;
  }, [onFinished]);

  const follow = useCallback(
    (begin: (signal: AbortSignal) => Promise<HighProbabilitySettlementRun | null>, rejoin: boolean) => {
      controller.current?.abort();
      const current = new AbortController();
      controller.current = current;
      const update = (next: WatchState) => {
        if (!current.signal.aborted) setState(next);
      };
      if (!rejoin) update({ kind: "starting" });
      void (async () => {
        try {
          let run = await begin(current.signal);
          if (run === null || current.signal.aborted) return;
          if (runFinished(run)) {
            if (rejoin) return;
            update({ kind: "finished", run });
            if (!current.signal.aborted) finished.current();
            return;
          }
          update({ kind: "watching", run });
          const deadline = Date.now() + WATCH_MS;
          for (let attempt = 0; !runFinished(run) && Date.now() < deadline && !current.signal.aborted; attempt += 1) {
            await waitForPoll(Math.min(4000, 1000 + attempt * 500), current.signal);
            if (current.signal.aborted) return;
            run = await api.highProbabilitySettlement(run.run_id, current.signal);
            if (runFinished(run)) {
              update({ kind: "finished", run });
              if (!current.signal.aborted) finished.current();
              return;
            }
            update({ kind: "watching", run });
          }
          if (!current.signal.aborted && !runFinished(run)) {
            update({ kind: "watch_timeout", run });
          }
        } catch (error) {
          if (current.signal.aborted || rejoin) return;
          errorSeq.current += 1;
          update({
            kind: "error",
            message: error instanceof Error ? error.message : "High-probability settlement failed.",
            seq: errorSeq.current,
          });
        }
      })();
    },
    [],
  );

  useEffect(() => {
    follow((signal) => api.activeHighProbabilitySettlement(signal), true);
    return () => controller.current?.abort();
  }, [follow]);

  const start = useCallback(() => {
    follow((signal) => api.startHighProbabilitySettlement(undefined, signal), false);
  }, [follow]);

  const running = state !== null && (state.kind === "starting" || state.kind === "watching");
  const message =
    state === null
      ? ""
      : state.kind === "starting"
        ? "Starting high-probability prediction settlement…"
        : state.kind === "watching"
          ? "Settling high-probability predictions across eligible finished fixtures…"
          : state.kind === "error"
            ? state.message
            : state.kind === "watch_timeout"
              ? "High-probability settlement is still running in the background. Click Settle High-Probability Predictions to check progress."
              : formatCompletionMessage(state.run);

  const feedbackKey =
    state === null
      ? null
      : state.kind === "starting"
        ? "hp-settlement:starting"
        : state.kind === "error"
          ? `hp-settlement:error:${state.seq}`
          : state.kind === "watch_timeout"
            ? `hp-settlement:${state.run.run_id}:timeout`
            : state.kind === "watching"
              ? `hp-settlement:${state.run.run_id}:watching`
              : `hp-settlement:${state.run.run_id}:${state.run.status}`;

  const isError =
    state?.kind === "error" || (state?.kind === "finished" && state.run.status !== "SUCCEEDED");
  const hasWarnings =
    state?.kind === "finished" &&
    state.run.status === "SUCCEEDED" &&
    ((state.run.summary?.fixtures_failed ?? 0) > 0 || (state.run.summary?.fixtures_pending ?? 0) > 0);
  const tone: FeedbackTone = isError
    ? "error"
    : state?.kind === "finished"
      ? hasWarnings
        ? "warning"
        : "success"
      : "info";
  const autoExpireMs =
    state?.kind === "finished" && !isError && !hasWarnings ? CLEAN_SUCCESS_EXPIRE_MS : undefined;

  return { running, message, feedbackKey, tone, autoExpireMs, start };
}

export function HighProbabilitySettlementButton({ control }: { control: HighProbabilitySettlementControl }) {
  return (
    <button
      type="button"
      className="score-refresh"
      aria-label="Settle High-Probability Predictions"
      title="Settle eligible high-probability market predictions for finished fixtures"
      disabled={control.running}
      aria-busy={control.running}
      onClick={control.start}
    >
      <Icon name={control.running ? "refresh" : "verified"} className={control.running ? "spinning" : ""} />
      <span>{control.running ? "Settling Predictions…" : "Settle High-Probability Predictions"}</span>
    </button>
  );
}

export function HighProbabilitySettlementStatus({ control }: { control: HighProbabilitySettlementControl }) {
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
