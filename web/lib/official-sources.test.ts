import { describe, expect, it } from "vitest";
import { officialOverview, officialScope } from "@/test-fixtures/official-sources";
import { parseOfficialOverview } from "./official-sources";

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
