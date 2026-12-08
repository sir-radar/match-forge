import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ExternalBulkApproval, type BulkRow } from "@/components/resolution/external-bulk-approval";

afterEach(() => vi.unstubAllGlobals());

const candidate = { home_team: "Home FC", away_team: "Away FC", competition: "Test League", kickoff_at: "2026-11-20T15:00:00Z", identity_status: "VERIFIED", date_relation: "SAME_DAY", competition_relation: "MATCH", orientation: "HOME_AWAY" };
const row = (id: string, category: "CONTEXTUAL_MATCH" | "NEEDS_REVIEW", reason: string): BulkRow => ({
  case_key: `external_prediction:${id}`, title: `Pick ${id}`, subtitle: "tips1960",
  proposal: { category, eligible: true, outcome: "READY", blocker: null, explanation: null, fixture_id: `fixture-${id}`, review_reason: reason, candidate, candidate_count: 1 },
});
const version = "a".repeat(64);

function respond(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

it("confirms each proposed association once and reports every outcome", async () => {
  const rows = [row("1", "CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY"), row("2", "NEEDS_REVIEW", "COMPETITION_UNCONFIRMED"), row("3", "NEEDS_REVIEW", "WEAK_CORROBORATION")];
  const requests: { url: string; body: { requests: { case_key: string; candidate: Record<string, string>; request_id?: string }[] } }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    requests.push({ url, body });
    if (url.endsWith("batch-preview")) return respond({ items: body.requests.map((decision: { case_key: string; action: string; reason: string; candidate: Record<string, string> }) => decision.case_key.endsWith("3")
      ? { case_key: decision.case_key, status: "BLOCKED", outcome: "NEEDS_INDIVIDUAL_REVIEW", error: "More than one candidate fixture is retained; choose one individually." }
      : { case_key: decision.case_key, status: "PREVIEWED", outcome: "READY", preview: { ...decision, detail: { case_key: decision.case_key }, allowed: true, evidence_version: version, qualification: { status: "QUALIFIED" } } }) });
    return respond({ succeeded: 1, blocked: 1, items: [
      { case_key: "external_prediction:1", status: "SUCCEEDED", outcome: "APPROVED", event: { request_id: body.requests[0].request_id, case_key: "external_prediction:1", action: "APPROVE", detail: {} } },
      { case_key: "external_prediction:2", status: "BLOCKED", outcome: "FAILED", error: "evidence or review changed; preview again before approval" },
    ] });
  }));
  const finished = vi.fn();
  render(<ExternalBulkApproval rows={rows} onClose={() => undefined} onFinished={finished} />);
  const dialog = screen.getByRole("dialog", { name: "Approve 3 fixture associations" });
  // Each external-to-MatchForge association is listed by category before anything is sent.
  expect(within(dialog).getByRole("region", { name: "Contextual Matches" })).toHaveTextContent("Pick 1");
  expect(within(dialog).getByRole("region", { name: "Needs Review" })).toHaveTextContent("The source names a different competition");
  expect(within(dialog).getAllByText(/Home FC vs Away FC · Test League/)).toHaveLength(3);
  fireEvent.click(screen.getByRole("button", { name: "Check selected records" }));
  await screen.findByText(/2 ready/);
  expect(requests[0].body.requests.map((item) => item.candidate.fixture_id)).toEqual(["fixture-1", "fixture-2", "fixture-3"]);
  expect(screen.getByText(/Excluded \(Needs individual review\)/)).toBeInTheDocument();
  const approve = screen.getByRole("button", { name: "Approve 2 associations" });
  expect(approve).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Owner credential"), { target: { value: "token" } });
  fireEvent.click(screen.getByLabelText(/I confirm each listed association/));
  fireEvent.click(approve);
  const results = await screen.findByRole("region", { name: "Bulk approval results" });
  expect(results).toHaveTextContent("1 approved, 0 already resolved, 1 skipped, 1 failed.");
  expect(results).toHaveTextContent("preview again before approval");
  expect(requests).toHaveLength(2);
  expect(requests[1].body.requests.map((item) => item.case_key)).toEqual(["external_prediction:1", "external_prediction:2"]);
  await waitFor(() => expect(finished).toHaveBeenCalledTimes(1));
  expect(finished.mock.calls[0][0].map((item: { outcome: string }) => item.outcome)).toEqual(["APPROVED", "FAILED", "NEEDS_INDIVIDUAL_REVIEW"]);
});

it("traps Tab focus inside the modal and restores focus to the trigger on close", () => {
  const trigger = document.createElement("button");
  trigger.textContent = "Open";
  document.body.appendChild(trigger);
  trigger.focus();
  try {
    const { unmount } = render(<ExternalBulkApproval rows={[row("1", "CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY")]} onClose={() => undefined} onFinished={() => undefined} />);
    const dialog = screen.getByRole("dialog", { name: "Approve 1 fixture association" });
    expect(document.activeElement).toBe(dialog);
    const closeButton = screen.getByRole("button", { name: "Close" });
    const checkButton = screen.getByRole("button", { name: "Check selected records" });
    // Shift+Tab from dialog wraps to the last focusable control.
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(checkButton);
    // Tab from last control wraps to the first focusable control.
    fireEvent.keyDown(checkButton, { key: "Tab" });
    expect(document.activeElement).toBe(closeButton);
    // Shift+Tab from first control wraps back to last.
    fireEvent.keyDown(closeButton, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(checkButton);
    unmount();
    expect(document.activeElement).toBe(trigger);
  } finally {
    trigger.remove();
  }
});
