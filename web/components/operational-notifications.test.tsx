import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OperationalNotifications } from "@/components/operational-notifications";
import {
  buildScoreRefreshRepairFailureNotification,
  clearOperationalNotificationsForTest,
  getOperationalNotificationHistory,
  reportOperationalNotification,
} from "@/lib/operational-notifications";
import { parseScoreRefresh } from "@/lib/score-refresh";

vi.mock("next/link", () => ({
  default: ({ href, children, prefetch: _p, ...props }: { href: string; children: React.ReactNode; prefetch?: boolean }) => (
    <a href={href} {...props}>{children}</a>
  ),
}));

function makeRefresh(fixtures: Array<{ id: string; name: string; comp?: string; issue: string; label: string }>, date = "2026-12-14", runId = "run-1") {
  return parseScoreRefresh({
    run_id: runId,
    status: "SUCCEEDED",
    date,
    timezone: "UTC",
    reused: false,
    repairs: [
      {
        worker: "COVERAGE_GAP_REPAIR",
        status: "DISPATCH_FAILED",
        failure_reason: "Background repair worker could not be started",
        issue_types: [fixtures[0].issue],
        fixture_count: fixtures.length,
        affected_fixtures: fixtures.map((f) => ({
          fixture_id: f.id,
          fixture_name: f.name,
          competition_name: f.comp ?? "Premier League",
          issue_type: f.issue,
          issue_label: f.label,
        })),
      },
    ],
  });
}

function memoryStorage(): Storage {
  const items = new Map<string, string>();
  return {
    get length() { return items.size; },
    clear: () => items.clear(),
    getItem: (key) => items.get(key) ?? null,
    key: (index) => [...items.keys()][index] ?? null,
    removeItem: (key) => { items.delete(key); },
    setItem: (key, value) => { items.set(key, String(value)); },
  };
}

describe("centralized operational notifications", () => {
  beforeEach(() => {
    Object.defineProperty(window, "localStorage", { value: memoryStorage(), configurable: true });
    clearOperationalNotificationsForTest();
  });

  afterEach(() => {
    cleanup();
  });

  it("groups multiple failed repairs into one notification and shows <= 4 fixtures inline", () => {
    const refresh = parseScoreRefresh({
      run_id: "run-group",
      status: "SUCCEEDED",
      date: "2026-12-14",
      timezone: "UTC",
      reused: false,
      repairs: [
        {
          worker: "RETRY_RECOVERABLE_MAPPINGS",
          status: "DISPATCH_FAILED",
          failure_reason: "Background repair worker could not be started",
          issue_types: ["MISSING_PROVIDER_MAPPING"],
          affected_fixtures: [
            { fixture_id: "f1", fixture_name: "Celtic vs Hibernian", competition_name: "Premiership", issue_type: "MISSING_PROVIDER_MAPPING", issue_label: "Missing provider mapping" },
          ],
        },
        {
          worker: "RESOLVE_DUPLICATES",
          status: "DISPATCH_FAILED",
          failure_reason: "Background repair worker could not be started",
          issue_types: ["DUPLICATE_FIXTURE"],
          affected_fixtures: [
            { fixture_id: "f2", fixture_name: "Roma vs Lazio", competition_name: "Serie A", issue_type: "DUPLICATE_FIXTURE", issue_label: "Duplicate fixture" },
          ],
        },
      ],
    });
    const note = buildScoreRefreshRepairFailureNotification(refresh)!;
    reportOperationalNotification(note);
    render(<OperationalNotifications />);

    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent("Score Refresh — Repair Dispatch Failed");
    expect(alerts[0]).toHaveTextContent("Repair dispatch failed for 2 fixtures.");
    expect(alerts[0]).toHaveTextContent("Celtic vs Hibernian (Premiership) — Missing provider mapping");
    expect(alerts[0]).toHaveTextContent("Roma vs Lazio (Serie A) — Duplicate fixture");
    expect(screen.queryByText(/View all/)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open provider-mapping reconciliation" })).toHaveAttribute("href", "/admin/providers/coverage");
    expect(screen.getByRole("link", { name: "Open duplicate resolution" })).toHaveAttribute("href", "/admin/resolution?tab=duplicates&fixture_id=f2");
  });

  it("previews 4 fixtures and opens View all modal with all 6 fixtures, reasons, and actions", () => {
    const six = [
      { id: "f1", name: "Celtic vs Hibernian", issue: "MISSING_PROVIDER_MAPPING", label: "Missing provider mapping" },
      { id: "f2", name: "Twente vs Sparta Rotterdam", issue: "PROVISIONAL_IDENTITY", label: "Identity resolution" },
      { id: "f3", name: "Roma vs Lazio", issue: "DUPLICATE_FIXTURE", label: "Duplicate fixture" },
      { id: "f4", name: "Rangers vs Celtic", issue: "KICKOFF_DRIFT", label: "Kickoff discrepancy" },
      { id: "f5", name: "Arsenal vs Chelsea", issue: "RESULT_CONFLICT", label: "Conflicting final score" },
      { id: "f6", name: "Porto vs Benfica", issue: "OBSERVATION_LINKAGE", label: "Observation linkage" },
    ];
    reportOperationalNotification(buildScoreRefreshRepairFailureNotification(makeRefresh(six))!);
    render(<OperationalNotifications />);

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Repair dispatch failed for 6 fixtures.");
    expect(alert).toHaveTextContent("Celtic vs Hibernian");
    expect(alert).toHaveTextContent("Rangers vs Celtic");
    expect(alert).not.toHaveTextContent("Arsenal vs Chelsea");
    expect(alert).not.toHaveTextContent("Porto vs Benfica");

    fireEvent.click(screen.getByRole("button", { name: "View all 6 affected fixtures" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Arsenal vs Chelsea/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Porto vs Benfica/)).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "Open result-conflict verification" })).toHaveAttribute("href", "/admin/resolution?tab=results&fixture_id=f5");
    expect(within(dialog).getByRole("link", { name: "Open Identity Resolution Center" })).toHaveAttribute("href", "/admin/resolution?fixture_id=f2");
    expect(within(dialog).getByRole("link", { name: "Inspect failed repair operation" })).toHaveAttribute("href", "/admin/data-sync");
  });

  it("deduplicates repeated refreshes, allows new distinct failures, and preserves history after dismissal", () => {
    const f1 = [{ id: "f1", name: "Celtic vs Hibernian", issue: "MISSING_PROVIDER_MAPPING", label: "Missing provider mapping" }];
    const n1 = buildScoreRefreshRepairFailureNotification(makeRefresh(f1, "2026-12-14", "run-a"))!;
    const n1Repeat = buildScoreRefreshRepairFailureNotification(makeRefresh(f1, "2026-12-14", "run-b"))!;

    reportOperationalNotification(n1);
    reportOperationalNotification(n1Repeat);
    expect(getOperationalNotificationHistory()).toHaveLength(1);

    render(<OperationalNotifications />);
    expect(screen.getAllByRole("alert")).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Dismiss notification" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    // Dismissal never deletes repair history.
    expect(getOperationalNotificationHistory()).toHaveLength(1);

    // A genuinely new distinct failure generates a new notification.
    const f2 = [{ id: "f2", name: "Roma vs Lazio", issue: "DUPLICATE_FIXTURE", label: "Duplicate fixture" }];
    const n2 = buildScoreRefreshRepairFailureNotification(makeRefresh(f2, "2026-12-14", "run-c"))!;
    act(() => {
      reportOperationalNotification(n2);
    });
    expect(getOperationalNotificationHistory()).toHaveLength(2);
    expect(screen.getByRole("alert")).toHaveTextContent("Roma vs Lazio");
  });
});
