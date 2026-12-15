"use client";

import { useSyncExternalStore } from "react";
import { dismissFeedback, useOperationDismissed } from "@/lib/operation-feedback";
import type { ScoreRefresh, ScoreRefreshRepair } from "@/lib/score-refresh";

export type AffectedFixtureItem = {
  fixtureId: string;
  fixtureName: string;
  competitionName?: string;
  issueType: string;
  issueLabel: string;
  failureReason?: string;
  actionLabel: string;
  actionHref: string;
};

export type OperationalNotification = {
  incidentKey: string;
  feature: string;
  title: string;
  summary: string;
  tone: "warning" | "error" | "info";
  runId?: string;
  inspectHref: string;
  inspectLabel: string;
  affectedFixtures: AffectedFixtureItem[];
  createdAt: string;
};

const ISSUE_LABELS: Record<string, string> = {
  DUPLICATE_FIXTURE: "Duplicate fixture",
  KICKOFF_DRIFT: "Kickoff discrepancy",
  PROVISIONAL_IDENTITY: "Identity resolution",
  IDENTITY_UNRESOLVED: "Identity resolution",
  MISSING_PROVIDER_MAPPING: "Missing provider mapping",
  OBSERVATION_LINKAGE: "Observation linkage",
  RESULT_CONFLICT: "Conflicting final score",
};

const STORE_EVENT = "mf:operational-notifications-changed";
const STORAGE_KEY = "mf-operational-notifications-v1";
const MAX_STORED = 25;

let cachedNotifications: OperationalNotification[] = [];
let hydrated = false;

function readStored(): OperationalNotification[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is OperationalNotification =>
        typeof item === "object" &&
        item !== null &&
        typeof (item as OperationalNotification).incidentKey === "string" &&
        typeof (item as OperationalNotification).title === "string" &&
        Array.isArray((item as OperationalNotification).affectedFixtures),
    );
  } catch {
    return [];
  }
}

function writeStored(items: OperationalNotification[]): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(items.slice(0, MAX_STORED)));
  } catch {
    /* Optional storage; in-memory store still notifies active listeners. */
  }
}

function ensureHydrated(): OperationalNotification[] {
  if (!hydrated && typeof window !== "undefined") {
    hydrated = true;
    cachedNotifications = readStored();
  }
  return cachedNotifications;
}

function notifyListeners(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(STORE_EVENT));
  }
}

function subscribe(onChange: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === STORAGE_KEY) {
      cachedNotifications = readStored();
      onChange();
    }
  };
  window.addEventListener("storage", onStorage);
  window.addEventListener(STORE_EVENT, onChange);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(STORE_EVENT, onChange);
  };
}

export function repairWorkflowAction(
  issueType: string,
  fixtureId?: string,
): { actionLabel: string; actionHref: string } {
  const query = fixtureId ? `?fixture_id=${encodeURIComponent(fixtureId)}` : "";
  switch (issueType) {
    case "DUPLICATE_FIXTURE":
      return {
        actionLabel: "Open duplicate resolution",
        actionHref: fixtureId
          ? `/admin/resolution?tab=duplicates&fixture_id=${encodeURIComponent(fixtureId)}`
          : "/admin/resolution?tab=duplicates",
      };
    case "PROVISIONAL_IDENTITY":
    case "IDENTITY_UNRESOLVED":
      return {
        actionLabel: "Open Identity Resolution Center",
        actionHref: `/admin/resolution${query}`,
      };
    case "MISSING_PROVIDER_MAPPING":
    case "OBSERVATION_LINKAGE":
      return {
        actionLabel: "Open provider-mapping reconciliation",
        actionHref: "/admin/provider-coverage",
      };
    case "RESULT_CONFLICT":
      return {
        actionLabel: "Open result-conflict verification",
        actionHref: fixtureId
          ? `/admin/resolution?tab=results&fixture_id=${encodeURIComponent(fixtureId)}`
          : "/admin/resolution?tab=results",
      };
    case "KICKOFF_DRIFT":
      return {
        actionLabel: "Open fixture date reconciliation",
        actionHref: `/admin/resolution${query}`,
      };
    default:
      return {
        actionLabel: "Inspect failed repair operation",
        actionHref: "/admin/data-sync",
      };
  }
}

function collectAffectedFixtures(failedRepairs: ScoreRefreshRepair[]): AffectedFixtureItem[] {
  const seen = new Set<string>();
  const items: AffectedFixtureItem[] = [];
  for (const repair of failedRepairs) {
    const defaultIssue = repair.issue_types?.[0] ?? "REPAIR_DISPATCH_FAILED";
    const reason = repair.failure_reason ?? "Background repair worker could not be started";
    const list = repair.affected_fixtures ?? [];
    if (list.length === 0) {
      const count = repair.fixture_count ?? 1;
      const key = `${repair.worker}:${defaultIssue}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const action = repairWorkflowAction(defaultIssue);
      items.push({
        fixtureId: key,
        fixtureName: `${count} ${count === 1 ? "fixture" : "fixtures"} (${repair.worker})`,
        issueType: defaultIssue,
        issueLabel: ISSUE_LABELS[defaultIssue] ?? defaultIssue,
        failureReason: reason,
        ...action,
      });
      continue;
    }
    for (const entry of list) {
      const issueType = entry.issue_type || defaultIssue;
      const dedupKey = `${entry.fixture_id}:${issueType}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      const action = repairWorkflowAction(issueType, entry.fixture_id);
      items.push({
        fixtureId: entry.fixture_id,
        fixtureName: entry.fixture_name || entry.fixture_id,
        ...(entry.competition_name ? { competitionName: entry.competition_name } : {}),
        issueType,
        issueLabel: entry.issue_label || ISSUE_LABELS[issueType] || issueType,
        failureReason: reason,
        ...action,
      });
    }
  }
  return items;
}

/** Build one grouped notification when any background repair dispatch failed in Score Refresh. */
export function buildScoreRefreshRepairFailureNotification(
  refresh: ScoreRefresh,
): OperationalNotification | null {
  const failed = (refresh.repairs ?? []).filter((r) => r.status === "DISPATCH_FAILED");
  if (failed.length === 0) return null;
  const affectedFixtures = collectAffectedFixtures(failed);
  const totalCount = affectedFixtures.length;
  const signature = affectedFixtures
    .map((item) => `${item.fixtureId}:${item.issueType}`)
    .sort()
    .join("|");
  const incidentKey = `op:score-refresh:repair-dispatch-failed:${refresh.date}:${signature}`;
  return {
    incidentKey,
    feature: "Score Refresh",
    title: "Score Refresh — Repair Dispatch Failed",
    summary: `Repair dispatch failed for ${totalCount} ${totalCount === 1 ? "fixture" : "fixtures"}.`,
    tone: "error",
    runId: refresh.run_id,
    inspectHref: "/admin/data-sync",
    inspectLabel: "Inspect failed repair operation",
    affectedFixtures,
    createdAt: new Date().toISOString(),
  };
}

/** Add or update a grouped operational notification; repeated identical incidents do not duplicate. */
export function reportOperationalNotification(notification: OperationalNotification): void {
  const current = ensureHydrated();
  const existingIdx = current.findIndex((item) => item.incidentKey === notification.incidentKey);
  if (existingIdx >= 0) {
    const existing = current[existingIdx];
    const next = [...current];
    next[existingIdx] = { ...notification, createdAt: existing.createdAt };
    cachedNotifications = next;
    writeStored(next);
    notifyListeners();
    return;
  }
  const next = [notification, ...current].slice(0, MAX_STORED);
  cachedNotifications = next;
  writeStored(next);
  notifyListeners();
}

export function dismissOperationalNotification(incidentKey: string): void {
  dismissFeedback(incidentKey);
}

export function getOperationalNotificationHistory(): readonly OperationalNotification[] {
  return ensureHydrated();
}

export function clearOperationalNotificationsForTest(): void {
  cachedNotifications = [];
  hydrated = true;
  if (typeof window !== "undefined") {
    try {
      window.localStorage.removeItem(STORAGE_KEY);
    } catch {
      /* ignore */
    }
  }
  notifyListeners();
}

export function useOperationalNotifications(): readonly OperationalNotification[] {
  return useSyncExternalStore(subscribe, ensureHydrated, () => []);
}

export function useIsOperationalNotificationDismissed(incidentKey: string): boolean {
  return useOperationDismissed(incidentKey);
}
