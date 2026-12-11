import { describe, expect, it, vi } from "vitest";
import { officialOverview, officialScope, officialWorkspace } from "@/test-fixtures/official-sources";
import { postEdit, postOfficial } from "./official-source-actions";
import { diagnosisText, parseOfficialDetail, parseOfficialOverview } from "./official-sources";

it("keeps official source conflict plans and owner lock errors distinct", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ plan: { accepted: false }, run: { run_id: "active" } }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ error: "Owner session locked" }, { status: 403 }));
  vi.stubGlobal("fetch", fetch);
  try {
    await expect(postEdit("publisher", "scope", { preview: true })).resolves.toMatchObject({ plan: { accepted: false }, run_id: "active" });
    await expect(postOfficial("publisher/scope/actions", { action: "run" })).rejects.toMatchObject({ message: "Owner session locked", code: "owner_locked" });
  } finally {
    vi.unstubAllGlobals();
  }
});

describe("official source contract", () => {
  it("parses the overview", () => {
    const parsed = parseOfficialOverview(officialOverview);
    expect(parsed.gate.canonical_writes).toBe("GATED");
    expect(parsed.scopes[0].actions[1]).toMatchObject({ action: "admit", enabled: false });
  });
  it("treats an unknown status as a release mismatch, not an empty list", () => {
    expect(() => parseOfficialOverview({ ...officialOverview, scopes: [{ ...officialScope, status: "LIVE" }] })).toThrow(/status/);
    expect(() => parseOfficialOverview({ ...officialOverview, scopes: undefined })).toThrow(/scopes/);
  });
  it("reads automation outcomes and diagnoses, and tolerates an older API without them", () => {
    expect(parseOfficialOverview(officialOverview).automation).toBeNull();
    expect(parseOfficialOverview(officialOverview).scopes[0]).toMatchObject({ outcome: null, diagnosis: null, repair_failures: 0 });
    const parsed = parseOfficialOverview({ ...officialOverview,
      scopes: [{ ...officialScope, outcome: "EXCEPTION", diagnosis: { code: "FIXTURE_ROUTE_CLIENT_RENDERED", detail: "8 read" },
        next_attempt_at: "2026-11-22T18:00:00Z", repair_failures: 2, candidate_resource: null }],
      automation: { engine: "e", outcomes: { WORKING: 3, EXCEPTION: 1, LATER: 9 }, exceptions: [{ diagnosis: "ACCESS_DENIED", scopes: 1 }],
        inspected_by_engine: 4, unresolved: 1, next_attempt_at: null, repaired: 3, scopes_with_snapshots: 3,
        fixtures: 120, results: 80, last_acquired_at: "2026-11-22T12:00:00Z",
        working: { verified: 2, awaiting_acquisition: 1, with_results: 1, fixtures_only: 1 }, scheduled_retries: 4 } });
    expect(parsed.automation?.working).toEqual({ verified: 2, awaiting_acquisition: 1, with_results: 1, fixtures_only: 1 });
    expect(parsed.automation?.scheduled_retries).toBe(4);
    expect(parsed.automation).toMatchObject({ outcomes: { WORKING: 3, EXCEPTION: 1 }, fixtures: 120, results: 80 });
    expect(parsed.scopes[0]).toMatchObject({ outcome: "EXCEPTION", repair_failures: 2, diagnosis: { code: "FIXTURE_ROUTE_CLIENT_RENDERED" } });
    expect(diagnosisText("ACCESS_DENIED")).toMatch(/403/);
    expect(diagnosisText("SOMETHING_NEW")).toBe("something new");
  });
});

describe("official source detail", () => {
  const history = { inspection: null, events: [], snapshots: [], runs: [] };
  it("reads official result decisions and tolerates older API builds without them", () => {
    expect(parseOfficialDetail({ scope: officialScope, history }).history.results).toEqual([]);
    const detail = parseOfficialDetail({ scope: officialScope, history: { ...history,
      result_counts: { CORRECT: 1 },
      results: [{ decision_id: "d1", snapshot_id: "s1", fixture_id: "f1", outcome: "CORRECT", official_home: 3, official_away: 1,
        score_basis: "REGULATION_90", canonical_status: "FINISHED", canonical_home: 2, canonical_away: 1,
        reason: "Official 3-1 replaces 2-1", home_team: "Alpha", away_team: "Beta", decided_at: "2026-11-22T10:00:00Z",
        applied_at: "2026-11-22T10:00:01Z" }] } });
    expect(detail.history.result_counts).toEqual({ CORRECT: 1 });
    expect(detail.history.results[0]).toMatchObject({ outcome: "CORRECT", official_home: 3, canonical_home: 2, applied_at: "2026-11-22T10:00:01Z" });
  });
});

describe("official source workspace", () => {
  const history = { inspection: null, events: [], snapshots: [], runs: [] };
  it("is null for an API build without source editing", () => {
    expect(parseOfficialDetail({ scope: officialScope, history }).workspace).toBeNull();
  });
  it("reads the editable state, guidance and revisions", () => {
    const detail = parseOfficialDetail({ scope: officialScope, history, workspace: { ...officialWorkspace,
      state: { ...officialWorkspace.state, evidence_urls: null, extraction: { version: 1 } },
      revisions: [{ event_id: 7, kind: "EDIT", revision_from: 1, revision_to: 2, actor: "OWNER", reason: "Corrected URL",
        recorded_at: "2026-11-22T10:00:00Z", changes: [{ field: "resources", label: "Resource URLs", before: [], after: [] }] }] } });
    expect(detail.workspace?.state.evidence_urls).toEqual([]);
    expect(detail.workspace?.state.resources[0]).toMatchObject({ primary: true });
    expect(detail.workspace?.revisions[0]).toMatchObject({ revision_from: 1, revision_to: 2 });
    expect(detail.workspace?.next_action.action).toBe("edit");
  });
  it("refuses a workspace without a primary-resource flag", () => {
    expect(() => parseOfficialDetail({ scope: officialScope, history, workspace: { ...officialWorkspace,
      state: { ...officialWorkspace.state, resources: [{ url: "https://x.org/", role: "UNSPECIFIED" }] } } })).toThrow(/primary/);
  });
});
