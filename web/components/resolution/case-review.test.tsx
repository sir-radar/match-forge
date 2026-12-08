import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CaseReview } from "@/components/resolution/case-review";
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: () => undefined, replace: () => undefined }) }));

it("shows a disputed result's claims and offers only the decisions the backend allows", () => {
  const key = "result_review:2e925259-3d02-5ab1-ad25-8207c9f24d8d";
  const action = (name: string, label: string, eligible: boolean) => ({ action: name, label, effect: "Decision only.", eligible, blocked_reason: eligible ? null : "No final official claim with both scores and a checksummed citation.", approval_required: true, options: [] });
  const guidance = {
    problem: "Sources give different score bases, such as the on-field score and an awarded result.", owner: "Result recovery and history qualification (independent owner review)",
    recommended: action("REQUEST_EVIDENCE", "Request more evidence", true),
    actions: [action("APPROVE", "Approve verified official result", false), action("REJECT", "Reject this evidence", true), action("REQUEST_EVIDENCE", "Request more evidence", true)],
    missing_evidence: ["Complete final APF ruling"], blockers: ["Automatic correction is paused for this fixture until the case is decided."],
    auto_recoverable: false, approval_required: true, expected_impact: "Served 0–3.", downstream: "A decision is recorded only.",
  };
  const claims = [
    { claim_id: "served", source: "MatchForge", authority: "SERVED", home: 0, away: 3, score_basis: "REGULATION_90" },
    { claim_id: "apf-on-field-0-4", source: "APF original match report", authority: "OFFICIAL", home: 0, away: 4, score_basis: "ON_FIELD_AT_STOPPAGE", finality: "UNKNOWN", citations: [{ url: "https://web.archive.org/apf", title: "APF report" }] },
  ];
  render(<CaseReview caseKey={key} go={() => undefined} onApplied={() => undefined} detail={{ ok: true, fetchedAt: "", data: { case_key: key, status: "NEEDS_ADMIN_REVIEW", evidence_version: "a".repeat(64), guidance, claims } }} />);
  expect(screen.getByText("APF original match report")).toBeInTheDocument();
  expect(screen.getByText(/On field at stoppage/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "APF report" })).toHaveAttribute("href", "https://web.archive.org/apf");
  expect(screen.getByText(/no retained checksum/)).toBeInTheDocument();
  expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(["Reject this evidence", "Request more evidence (recommended)"]);
  expect(screen.getByText("Approve verified official result", { selector: "strong" }).closest("li")).toHaveTextContent("checksummed citation");
  expect(screen.getByText(/Automatic correction is paused/, { selector: "li" })).toBeInTheDocument();
});

it("shows which fixture serves a duplicated match and why the others are held", () => {
  const key = "fixture_record:ec672aa9-6909-5c39-bee3-eec7641dc09d";
  const guidance = { problem: "Provisional fixture identity.", owner: "Fixture identity", recommended: null, actions: [], missing_evidence: [], blockers: [], auto_recoverable: true, approval_required: false, expected_impact: "", downstream: "" };
  const same_event = {
    status: "AUTO_RESOLVED", representative_fixture_id: "766e331f", reasons: [],
    members: [
      { fixture_id: "766e331f", home: "Parma", away: "AS Roma", providers: ["fotmob"] },
      { fixture_id: "ec672aa9", home: "Parma", away: "Roma", providers: ["pitchapi"] },
    ],
  };
  render(<CaseReview caseKey={key} go={() => undefined} onApplied={() => undefined} detail={{ ok: true, fetchedAt: "", data: { case_key: key, status: "PROVISIONAL", evidence_version: "b".repeat(64), guidance, same_event } }} />);
  expect(screen.getByText("Same match")).toBeInTheDocument();
  expect(screen.getByText(/Auto resolved · 2 fixtures/)).toBeInTheDocument();
  expect(screen.getByText(/Parma vs AS Roma · fotmob · served/)).toBeInTheDocument();
  expect(screen.getByText(/Parma vs Roma · pitchapi/)).not.toHaveTextContent("served");
});

it("renders non-http citation URLs as plain text instead of links", () => {
  const key = "result_review:unsafe-url";
  const guidance = { problem: "Disputed score.", owner: "Result review", recommended: null, actions: [], missing_evidence: [], blockers: [], auto_recoverable: false, approval_required: false, expected_impact: "", downstream: "" };
  const claims = [
    { claim_id: "c1", source: "Feed", authority: "OFFICIAL", home: 1, away: 0, citations: [{ url: "javascript:alert(1)", title: "Untrusted citation" }] },
  ];
  render(<CaseReview caseKey={key} go={() => undefined} onApplied={() => undefined} detail={{ ok: true, fetchedAt: "", data: { case_key: key, status: "NEEDS_ADMIN_REVIEW", evidence_version: "c".repeat(64), guidance, claims } }} />);
  expect(screen.getByText(/Untrusted citation/, { selector: "li" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Untrusted citation" })).toBeNull();
});
