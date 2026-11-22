// @vitest-environment node
import { describe, expect, it } from "vitest";
import { hiddenCount, toggled, withDisplayed, without } from "@/lib/bulk-selection";
import { bulkProposal, type CaseItem } from "@/lib/resolution";

describe("bulk selection", () => {
  it("keeps selections across views, counts hidden ones and respects the limit", () => {
    let selection = toggled(new Map<string, number>(), "a", 1, 3);
    selection = withDisplayed(selection, [{ key: "b", item: 2 }, { key: "c", item: 3 }, { key: "d", item: 4 }], 3);
    expect([...selection.keys()]).toEqual(["a", "b", "c"]);
    expect(hiddenCount(selection, ["b"])).toBe(2);
    expect(toggled(selection, "d", 4, 3).has("d")).toBe(false);
    expect(toggled(selection, "a", 1, 3).has("a")).toBe(false);
    expect([...without(selection, ["a", "c"]).keys()]).toEqual(["b"]);
  });
});

describe("bulk proposal contract", () => {
  const base: CaseItem = { case_key: "external_prediction:x", status: "CONTEXTUAL_MATCH", problem: "", next_step: "" };
  const candidate = { home_team: "Home", away_team: "Away", competition: "League", kickoff_at: "2026-11-20T15:00:00Z", identity_status: "VERIFIED", date_relation: "SAME_DAY", competition_relation: "MATCH", orientation: "HOME_AWAY" };
  const bulk = { category: "CONTEXTUAL_MATCH", eligible: true, outcome: "READY", blocker: null, explanation: null, fixture_id: "f", review_reason: "UNIQUE_SAME_DAY", candidate, candidate_count: 1 };

  it("reads the backend's proposal and its reasons", () => {
    expect(bulkProposal(base)).toBeNull();
    expect(bulkProposal({ ...base, bulk })?.fixture_id).toBe("f");
    const held = bulkProposal({ ...base, bulk: { ...bulk, eligible: false, outcome: "NEEDS_INDIVIDUAL_REVIEW", blocker: "MULTIPLE_CANDIDATES", explanation: "Choose individually.", fixture_id: null, candidate: null } });
    expect(held?.explanation).toBe("Choose individually.");
  });
  it("rejects an eligible proposal without a fixture or with an unknown category", () => {
    expect(() => bulkProposal({ ...base, bulk: { ...bulk, fixture_id: null } })).toThrow();
    expect(() => bulkProposal({ ...base, bulk: { ...bulk, category: "UNMATCHED" } })).toThrow();
    expect(() => bulkProposal({ ...base, bulk: { ...bulk, outcome: "DONE" } })).toThrow();
  });
});
