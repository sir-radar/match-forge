import { describe, expect, it } from "vitest";
import { officialOverview, officialScope, officialWorkspace } from "@/test-fixtures/official-sources";
import { parseOfficialDetail, parseOfficialOverview } from "./official-sources";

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
