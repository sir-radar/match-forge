"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { displayDay } from "@/lib/display-date";
import { Icon } from "@/components/icon";
import { CLEAN_SUCCESS_EXPIRE_MS, OperationFeedbackNotice, type FeedbackTone } from "@/components/operation-feedback";
import { useVisibleFeedbackKeys } from "@/lib/operation-feedback";
import { type ScoreRefresh, scoreRefreshFinished, scoreRefreshMessage } from "@/lib/score-refresh";
import {
  type DuplicateResolution, duplicateResolution, duplicateResolutionFinished,
  duplicateResolutionMessage, startDuplicateResolution,
} from "@/lib/duplicate-resolution";
import {
  type FixtureDateCorrection, fixtureDateCorrection, fixtureDateCorrectionFinished,
  fixtureDateCorrectionMessage, startFixtureDateCorrection,
} from "@/lib/fixture-date-correction";

export type CompetitionActionKind = "scores" | "duplicates" | "dates";

type AnyRun = ScoreRefresh | DuplicateResolution | FixtureDateCorrection;

type ActionWatch =
  | { kind: "starting" }
  | { kind: "watching"; run: AnyRun }
  | { kind: "finished"; run: AnyRun }
  | { kind: "watch_timeout"; run: AnyRun }
  | { kind: "error"; message: string; seq: number };

type StoredRun = { kind: CompetitionActionKind; date: string; competitionId: string; runId: string };

const STORAGE_KEY = "mf-competition-integrity-v1";
const POLL_MS = 1200;
const WATCH_MS = 10 * 60_000;

function slotKey(date: string, competitionId: string, kind: CompetitionActionKind): string {
  return `${date}:${competitionId}:${kind}`;
}

function readStoredRuns(): Record<string, StoredRun> {
  if (typeof window === "undefined") return {};
  try {
    const parsed: unknown = JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? "{}");
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, StoredRun>) : {};
  } catch {
    return {};
  }
}

function writeStoredRun(key: string, value: StoredRun | null): void {
  if (typeof window === "undefined") return;
  try {
    const current = readStoredRuns();
    if (value === null) delete current[key];
    else current[key] = value;
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(current));
  } catch {
    /* Storage is optional. */
  }
}

function isFinished(kind: CompetitionActionKind, run: AnyRun): boolean {
  if (kind === "scores") return scoreRefreshFinished(run as ScoreRefresh);
  if (kind === "duplicates") return duplicateResolutionFinished(run as DuplicateResolution);
  return fixtureDateCorrectionFinished(run as FixtureDateCorrection);
}

function formatRunMessage(kind: CompetitionActionKind, state: ActionWatch): string {
  if (state.kind === "starting") {
    return kind === "scores" ? "Refreshing scores…" : kind === "duplicates" ? "Resolving duplicates…" : "Correcting fixture dates…";
  }
  if (state.kind === "error") return state.message;
  if (state.kind === "watch_timeout") {
    return "Operation is still running in the background. Click the icon to check progress.";
  }
  if (kind === "scores") return scoreRefreshMessage(state.run as ScoreRefresh);
  if (kind === "duplicates") return duplicateResolutionMessage(state.run as DuplicateResolution);
  return fixtureDateCorrectionMessage(state.run as FixtureDateCorrection);
}

function feedbackMeta(
  date: string,
  competitionId: string,
  kind: CompetitionActionKind,
  state: ActionWatch,
): { key: string; tone: FeedbackTone; autoExpireMs?: number } {
  if (state.kind === "starting") {
    return { key: `comp-${kind}:${date}:${competitionId}:starting`, tone: "info" };
  }
  if (state.kind === "error") {
    return { key: `comp-${kind}:${date}:${competitionId}:error:${state.seq}`, tone: "error" };
  }
  if (state.kind === "watch_timeout") {
    return { key: `comp-${kind}:${state.run.run_id}:timeout`, tone: "info" };
  }
  const run = state.run;
  if (state.kind === "watching") {
    return { key: `comp-${kind}:${run.run_id}:${run.status}`, tone: "info" };
  }
  if (run.status !== "SUCCEEDED") {
    return { key: `comp-${kind}:${run.run_id}:${run.status}`, tone: "error" };
  }
  let hasWarnings = false;
  let revision: string = run.status;
  if (kind === "scores") {
    const r = run as ScoreRefresh;
    hasWarnings = Boolean(r.states?.UNRESOLVED || r.states?.CONFLICTING || r.states?.TEMPORARILY_UNAVAILABLE);
    revision = `${r.status}:${r.recovered ?? 0}`;
  } else if (kind === "duplicates") {
    const r = run as DuplicateResolution;
    hasWarnings = Boolean(r.result?.remaining.length || r.result?.cluster_errors.length);
    revision = `${r.status}:${r.result?.resolved ?? 0}`;
  } else {
    const r = run as FixtureDateCorrection;
    hasWarnings = Boolean(r.result?.unresolved_cases.length || Object.keys(r.result?.provider_errors ?? {}).length);
    revision = `${r.status}:${r.result?.relocated ?? 0}`;
  }
  return {
    key: `comp-${kind}:${run.run_id}:${revision}`,
    tone: hasWarnings ? "warning" : "success",
    autoExpireMs: hasWarnings ? undefined : CLEAN_SUCCESS_EXPIRE_MS,
  };
}

export type CompetitionActionView = {
  kind: CompetitionActionKind;
  running: boolean;
  message: string;
  feedbackKey: string;
  tone: FeedbackTone;
  autoExpireMs?: number;
};

export type CompetitionIntegrityControls = {
  date: string;
  future: boolean;
  start: (competitionId: string, kind: CompetitionActionKind) => void;
  isRunning: (competitionId: string, kind: CompetitionActionKind) => boolean;
  feedbackFor: (competitionId: string) => CompetitionActionView[];
  feedbackKeys: string[];
};

export function useCompetitionIntegrity(date: string, onUpdated: () => void): CompetitionIntegrityControls {
  const [watches, setWatches] = useState<Record<string, ActionWatch>>({});
  const controllers = useRef<Record<string, AbortController>>({});
  const errorSeq = useRef(0);
  const updatedRef = useRef(onUpdated);
  useEffect(() => { updatedRef.current = onUpdated; }, [onUpdated]);

  const follow = useCallback((
    competitionId: string,
    kind: CompetitionActionKind,
    begin: (signal: AbortSignal) => Promise<AnyRun>,
    poll: (runId: string, signal: AbortSignal) => Promise<AnyRun>,
    rejoin = false,
  ) => {
    const key = slotKey(date, competitionId, kind);
    controllers.current[key]?.abort();
    const controller = new AbortController();
    controllers.current[key] = controller;
    const setSlot = (next: ActionWatch | null) => {
      if (controller.signal.aborted) return;
      setWatches((prev) => {
        if (next === null) {
          if (!(key in prev)) return prev;
          const copy = { ...prev };
          delete copy[key];
          return copy;
        }
        return { ...prev, [key]: next };
      });
    };
    if (!rejoin) setSlot({ kind: "starting" });

    void (async () => {
      try {
        let run = await begin(controller.signal);
        if (isFinished(kind, run)) {
          writeStoredRun(key, null);
          if (rejoin) {
            setSlot(null);
            return;
          }
          setSlot({ kind: "finished", run });
          if (!controller.signal.aborted) updatedRef.current();
          return;
        }
        writeStoredRun(key, { kind, date, competitionId, runId: run.run_id });
        setSlot({ kind: "watching", run });
        const deadline = Date.now() + WATCH_MS;
        while (!isFinished(kind, run) && Date.now() < deadline && !controller.signal.aborted) {
          await wait(POLL_MS, controller.signal);
          if (controller.signal.aborted) return;
          run = await poll(run.run_id, controller.signal);
          if (isFinished(kind, run)) {
            writeStoredRun(key, null);
            setSlot({ kind: "finished", run });
            if (!controller.signal.aborted) updatedRef.current();
            return;
          }
          setSlot({ kind: "watching", run });
        }
        if (!controller.signal.aborted && !isFinished(kind, run)) {
          setSlot({ kind: "watch_timeout", run });
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        errorSeq.current += 1;
        setSlot({
          kind: "error",
          message: error instanceof Error ? error.message : "Operation failed.",
          seq: errorSeq.current,
        });
      }
    })();
  }, [date]);

  useEffect(() => {
    const stored = readStoredRuns();
    const active = Object.values(stored).filter((entry) => entry.date === date);
    for (const entry of active) {
      if (entry.kind === "scores") {
        follow(entry.competitionId, "scores", (s) => api.scoreRefresh(entry.runId, s), (id, s) => api.scoreRefresh(id, s), true);
      } else if (entry.kind === "duplicates") {
        follow(entry.competitionId, "duplicates", (s) => duplicateResolution(entry.runId, s), (id, s) => duplicateResolution(id, s), true);
      } else {
        follow(entry.competitionId, "dates", (s) => fixtureDateCorrection(entry.runId, s), (id, s) => fixtureDateCorrection(id, s), true);
      }
    }
    const activeControllers = controllers.current;
    return () => {
      for (const controller of Object.values(activeControllers)) controller.abort();
      controllers.current = {};
    };
  }, [date, follow]);

  const start = useCallback((competitionId: string, kind: CompetitionActionKind) => {
    if (kind === "scores") {
      follow(
        competitionId,
        "scores",
        (signal) => api.startScoreRefresh(date, signal, competitionId),
        (runId, signal) => api.scoreRefresh(runId, signal),
      );
    } else if (kind === "duplicates") {
      follow(
        competitionId,
        "duplicates",
        (signal) => startDuplicateResolution(date, signal, competitionId),
        (runId, signal) => duplicateResolution(runId, signal),
      );
    } else {
      follow(
        competitionId,
        "dates",
        (signal) => startFixtureDateCorrection(date, signal, competitionId),
        (runId, signal) => fixtureDateCorrection(runId, signal),
      );
    }
  }, [date, follow]);

  const isRunning = useCallback((competitionId: string, kind: CompetitionActionKind) => {
    const state = watches[slotKey(date, competitionId, kind)];
    return state !== undefined && (state.kind === "starting" || state.kind === "watching");
  }, [date, watches]);

  const feedbackFor = useCallback((competitionId: string): CompetitionActionView[] => {
    const items: CompetitionActionView[] = [];
    for (const kind of ["scores", "duplicates", "dates"] as const) {
      const state = watches[slotKey(date, competitionId, kind)];
      if (!state) continue;
      const meta = feedbackMeta(date, competitionId, kind, state);
      items.push({
        kind,
        running: state.kind === "starting" || state.kind === "watching",
        message: formatRunMessage(kind, state),
        feedbackKey: meta.key,
        tone: meta.tone,
        autoExpireMs: meta.autoExpireMs,
      });
    }
    return items;
  }, [date, watches]);

  const feedbackKeys = useMemo(() => {
    const keys: string[] = [];
    const prefix = `${date}:`;
    for (const [k, state] of Object.entries(watches)) {
      if (!k.startsWith(prefix)) continue;
      const rest = k.slice(prefix.length);
      const lastColon = rest.lastIndexOf(":");
      if (lastColon <= 0) continue;
      const competitionId = rest.slice(0, lastColon);
      const kind = rest.slice(lastColon + 1) as CompetitionActionKind;
      keys.push(feedbackMeta(date, competitionId, kind, state).key);
    }
    return keys;
  }, [date, watches]);

  return { date, future: date > displayDay(), start, isRunning, feedbackFor, feedbackKeys };
}

export function CompetitionIntegrityButtons({
  competitionId,
  controls,
}: {
  competitionId: string;
  controls: CompetitionIntegrityControls;
}) {
  const scoresRunning = controls.isRunning(competitionId, "scores");
  const duplicatesRunning = controls.isRunning(competitionId, "duplicates");
  const datesRunning = controls.isRunning(competitionId, "dates");

  return (
    <div className="competition-integrity-actions" role="group" aria-label="Competition integrity controls">
      <button
        type="button"
        className="competition-integrity-btn"
        aria-label="Refresh scores"
        title="Refresh scores"
        data-tooltip="Refresh scores"
        data-testid="competition-refresh-scores"
        disabled={controls.future || scoresRunning}
        aria-busy={scoresRunning}
        onClick={() => controls.start(competitionId, "scores")}
      >
        <Icon name="refresh" className={scoresRunning ? "spinning" : ""} />
      </button>
      <button
        type="button"
        className="competition-integrity-btn"
        aria-label="Resolve duplicates"
        title="Resolve duplicates"
        data-tooltip="Resolve duplicates"
        data-testid="competition-resolve-duplicates"
        disabled={duplicatesRunning}
        aria-busy={duplicatesRunning}
        onClick={() => controls.start(competitionId, "duplicates")}
      >
        <Icon name="git-merge" className={duplicatesRunning ? "spinning" : ""} />
      </button>
      <button
        type="button"
        className="competition-integrity-btn"
        aria-label="Correct fixture dates"
        title="Correct fixture dates"
        data-tooltip="Correct fixture dates"
        data-testid="competition-correct-dates"
        disabled={datesRunning}
        aria-busy={datesRunning}
        onClick={() => controls.start(competitionId, "dates")}
      >
        <Icon name="calendar-check" className={datesRunning ? "spinning" : ""} />
      </button>
    </div>
  );
}

export function CompetitionIntegrityFeedback({
  competitionId,
  controls,
}: {
  competitionId: string;
  controls: CompetitionIntegrityControls;
}) {
  const items = controls.feedbackFor(competitionId);
  const visibleKeys = useVisibleFeedbackKeys(items.map((item) => item.feedbackKey));
  if (!visibleKeys.length) return null;
  return (
    <div className="competition-integrity-feedback" data-testid="competition-integrity-feedback">
      {items.map((item) => (
        <OperationFeedbackNotice
          key={item.feedbackKey}
          operationKey={item.feedbackKey}
          tone={item.tone}
          autoExpireMs={item.autoExpireMs}
          className="score-refresh-status"
        >
          <p>{item.message}</p>
        </OperationFeedbackNotice>
      ))}
    </div>
  );
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
  });
}
