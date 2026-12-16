"use client";

import { useEffect, useState } from "react";
import { Icon } from "@/components/icon";
import type { SyncRun } from "@/lib/contracts";

type RecoverySummary = {
  status?: string;
  records_checked?: number;
  auto_matched_single_recommendation?: number;
  duplicate_groups_resolved?: number;
  team_aliases_repaired?: number;
  competition_aliases_repaired?: number;
  missing_fixtures_recovered?: number;
  fixtures_admitted?: number;
  matched_after_recovery?: number;
  matched?: number;
  awaiting_evidence?: number;
  owner_decision_required?: number;
  provider_lookup_failures?: number;
  failed?: number;
};

type RecoveryErrorBody = {
  error?: string;
  active_run_id?: string;
};

const POLL_MS = 1000;

function extractRecovery(run: SyncRun): RecoverySummary {
  const raw = run.summary?.recovery;
  if (raw && typeof raw === "object") return raw as RecoverySummary;
  return (run.summary ?? {}) as RecoverySummary;
}

function formatSummaryLine(summary: RecoverySummary): string {
  const reviewed = summary.records_checked ?? 0;
  const matched = summary.matched ?? summary.auto_matched_single_recommendation ?? 0;
  const duplicates = summary.duplicate_groups_resolved ?? 0;
  const aliases = (summary.team_aliases_repaired ?? 0) + (summary.competition_aliases_repaired ?? 0);
  const fixtures = summary.missing_fixtures_recovered ?? summary.fixtures_admitted ?? 0;
  const owner = summary.owner_decision_required ?? 0;
  const waiting = summary.awaiting_evidence ?? 0;
  const failures = summary.provider_lookup_failures ?? 0;
  const parts = [
    `${reviewed} reviewed`,
    `${matched} automatically matched`,
    `${duplicates} duplicate groups resolved`,
    ...(aliases > 0 ? [`${aliases} aliases repaired`] : []),
    `${fixtures} fixtures recovered`,
    `${owner} still require review`,
    ...(waiting > 0 ? [`${waiting} awaiting evidence`] : []),
    ...(failures > 0 ? [`${failures} provider lookup failures`] : []),
  ];
  return parts.join(" · ");
}

export function ResolveAwaitingReviewsControl({
  source,
  onCompleted,
}: {
  source?: string;
  onCompleted: () => void;
}) {
  const [run, setRun] = useState<SyncRun | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const active = Boolean(run && (run.status === "QUEUED" || run.status === "RUNNING"));
  const activeRunId = active ? run?.run_id : undefined;

  useEffect(() => {
    if (!activeRunId) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const res = await fetch(`/admin/api/sync-runs/${encodeURIComponent(activeRunId)}`);
        if (!res.ok || cancelled) return;
        const next = (await res.json()) as SyncRun;
        if (cancelled) return;
        setRun(next);
        if (next.status !== "QUEUED" && next.status !== "RUNNING") {
          onCompleted();
        }
      } catch {
        // Keep polling on transient read failure until terminal or unmounted.
      }
    };
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeRunId, onCompleted]);

  const startRecovery = async () => {
    setStarting(true);
    setError(null);
    try {
      const response = await fetch("/admin/api/sync/recover-external-fixture-reviews", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(source ? { source } : {}),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as RecoveryErrorBody;
        if (response.status === 409 && body.active_run_id) {
          const existing = await fetch(
            `/admin/api/sync-runs/${encodeURIComponent(body.active_run_id)}`,
          );
          if (existing.ok) {
            setRun((await existing.json()) as SyncRun);
            return;
          }
        }
        setError(body.error ?? "Could not start awaiting fixture review recovery");
        return;
      }
      const created = (await response.json()) as SyncRun;
      setRun(created);
      if (created.status !== "QUEUED" && created.status !== "RUNNING") {
        onCompleted();
      }
    } catch {
      setError("Could not reach recovery service");
    } finally {
      setStarting(false);
    }
  };

  const busy = starting || active;
  const tooltip = busy ? "Processing Awaiting Fixture Reviews…" : "Resolve Awaiting Fixture Reviews";
  const completedSummary =
    run && run.status === "SUCCEEDED" ? formatSummaryLine(extractRecovery(run)) : null;

  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        disabled={busy}
        aria-busy={busy}
        aria-label="Resolve Awaiting Fixture Reviews"
        title={tooltip}
        data-tooltip={tooltip}
        data-testid="resolve-awaiting-reviews"
        onClick={() => void startRecovery()}
        className="icon-action-btn icon-action-toolbar icon-action-primary"
      >
        <Icon name="refresh" className={busy ? "spinning" : ""} />
      </button>
      {completedSummary && (
        <span role="status" aria-live="polite" className="font-mono text-mf-11 text-mf-primary">
          {completedSummary}
        </span>
      )}
      {run && (run.status === "FAILED" || run.status === "CANCELLED") && (
        <span role="alert" className="font-mono text-mf-11 text-mf-error">
          {run.error_message ?? `Recovery ${run.status.toLowerCase()}`}
        </span>
      )}
      {error && (
        <span role="alert" className="font-mono text-mf-11 text-mf-error">
          {error}
        </span>
      )}
    </div>
  );
}
