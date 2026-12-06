import { describe, expect, it } from "vitest";
import { duplicateResolutionMessage, parseDuplicateResolution } from "@/lib/duplicate-resolution";

describe("duplicate resolution", () => {
  it("summarises resolved conflicts, corrected kickoffs, aliases and what remains", () => {
    const run = parseDuplicateResolution({
      run_id: "r", status: "SUCCEEDED", date: "2026-12-05", timezone: "Africa/Lagos", reused: false,
      result: {
        status: "COMPLETED", resolved: 3, outcomes: { RESOLVED: 3, BLOCKED: 1 }, duration_ms: 1840,
        kickoff_corrections: [{ status: "APPLIED", prior_kickoff_at: "a", kickoff_at: "b" }, { status: "UNRESOLVED", prior_kickoff_at: "a", kickoff_at: null }],
        aliases: [{ name: "Ipswich Town", side: "away" }],
        remaining: [{ fixture_ids: ["x", "y"], blockers: ["SCORE_CONFLICT"], fixtures: [] }],
        unexamined_clusters: 0, cluster_errors: [], affected_dates: ["2026-12-05"],
      },
    });
    expect(duplicateResolutionMessage(run)).toBe("3 conflicts resolved · 1 kickoff corrected · 1 kickoff without enough evidence · 1 alias reconciled · 1 need review · 1.8 s");
  });

  it("reports a running or failed run without claiming results", () => {
    expect(duplicateResolutionMessage(parseDuplicateResolution({ run_id: "r", status: "RUNNING", date: "d", timezone: "UTC", reused: true }))).toMatch(/already being resolved/);
    expect(duplicateResolutionMessage(parseDuplicateResolution({ run_id: "r", status: "FAILED", date: "d", timezone: "UTC" }))).toMatch(/could not finish/);
    expect(() => parseDuplicateResolution({ status: "SUCCEEDED" })).toThrow();
  });
});
