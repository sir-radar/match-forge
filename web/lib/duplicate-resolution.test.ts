import { describe, expect, it } from "vitest";
import { duplicateResolutionMessage, parseDuplicateResolution } from "@/lib/duplicate-resolution";
import { fixtureDateCorrectionMessage, parseFixtureDateCorrection } from "@/lib/fixture-date-correction";
import { forgetRun, rememberRun, storedRun } from "@/lib/persisted-run";

it("keeps active runs separate by operation and matchday, and tolerates unavailable storage", () => {
  window.sessionStorage.clear();
  rememberRun("duplicate", "2026-12-05", "run-a");
  rememberRun("duplicate", "2026-12-06", "run-b");
  rememberRun("correction", "2026-12-05", "run-c");
  expect(storedRun("duplicate", "2026-12-05")).toBe("run-a");
  expect(storedRun("correction", "2026-12-05")).toBe("run-c");
  forgetRun("duplicate", "2026-12-05");
  expect(storedRun("duplicate", "2026-12-05")).toBeNull();
  expect(storedRun("duplicate", "2026-12-06")).toBe("run-b");
  window.sessionStorage.setItem("duplicate", "broken json");
  expect(storedRun("duplicate", "2026-12-06")).toBeNull();
  expect(() => rememberRun("duplicate", "2026-12-06", "run-d")).not.toThrow();
  expect(() => forgetRun("duplicate", "2026-12-06")).not.toThrow();
});

describe("duplicate resolution", () => {
  it("summarises resolved conflicts, corrected kickoffs, aliases and what remains", () => {
    const run = parseDuplicateResolution({
      run_id: "r", status: "SUCCEEDED", date: "2026-12-05", timezone: "Africa/Lagos", reused: false,
      result: {
        status: "COMPLETED", resolved: 3, outcomes: { RESOLVED: 3, BLOCKED: 1 }, duration_ms: 1840,
        kickoff_corrections: [{ status: "APPLIED", prior_kickoff_at: "a", kickoff_at: "b" }, { status: "UNRESOLVED", prior_kickoff_at: "a", kickoff_at: null }],
        aliases: [{ name: "Ipswich Town", side: "away" }],
        remaining: [
          { fixture_ids: ["x", "y"], disposition: "OWNER_DECISION", blockers: ["SCORE_CONFLICT"], fixtures: [] },
          { fixture_ids: ["p", "q"], disposition: "AWAITING_EVIDENCE", blockers: [], refusal: "AWAITING_EVIDENCE:NO_VERIFIED_MEMBER", fixtures: [] },
        ],
        dismissed: [{ fixture_ids: ["m", "n"], blockers: ["DIFFERING_TEAMS_HAVE_MET"], fixtures: [] }],
        team_identity: { seeds: 4, evaluated: 9, eligible: 2, merged: 2 },
        unexamined_clusters: 0, cluster_errors: [], affected_dates: ["2026-12-05"],
      },
    });
    expect(duplicateResolutionMessage(run)).toBe("3 conflicts resolved · 1 kickoff corrected · 1 kickoff without enough evidence · 1 alias reconciled · 2 split teams merged · 1 proven separate match dismissed · 1 awaiting evidence, rechecked automatically · 1 need your decision · 1.8 s");
  });

  it("reports a running or failed run without claiming results", () => {
    expect(duplicateResolutionMessage(parseDuplicateResolution({ run_id: "r", status: "RUNNING", date: "d", timezone: "UTC", reused: true }))).toMatch(/already being resolved/);
    expect(duplicateResolutionMessage(parseDuplicateResolution({ run_id: "r", status: "FAILED", date: "d", timezone: "UTC" }))).toMatch(/could not finish/);
    expect(() => parseDuplicateResolution({ status: "SUCCEEDED" })).toThrow();
  });
});

describe("fixture date correction", () => {
  it("summarises examined, relocated, consolidated, recovered, confirmed, unresolved and duration", () => {
    const run = parseFixtureDateCorrection({
      run_id: "d-1", status: "SUCCEEDED", date: "2026-12-08", timezone: "Africa/Lagos", reused: false,
      result: {
        status: "COMPLETED",
        fixtures_examined: 20,
        incorrectly_dated_identified: 4,
        relocated: 2,
        duplicates_consolidated: 1,
        missing_results_recovered: 1,
        statuses_corrected: 2,
        confirmed_correct: 15,
        awaiting_evidence: 1,
        owner_intervention_required: 1,
        duration_ms: 1450,
        relocations: [{
          fixture_id: "f-1", home: "Arsenal", away: "Chelsea", competition: "Premier League",
          old_kickoff_at: "2026-12-08T15:00:00Z", new_kickoff_at: "2026-12-09T19:45:00Z",
          old_matchday: "2026-12-08", new_matchday: "2026-12-09", authority: "SOCCERWAY", action: "RELOCATED",
        }],
        unresolved_cases: [],
        affected_dates: ["2026-12-08", "2026-12-09"],
        provider_errors: {},
        errors: [],
      },
    });
    expect(fixtureDateCorrectionMessage(run)).toBe(
      "20 examined · 4 wrong-day identified · 2 relocated · 1 consolidated · 1 result recovered · 2 statuses corrected · 15 confirmed correct · 1 awaiting evidence · 1 need owner review · 1.4 s",
    );
  });

  it("reports awaiting results resolved and inconclusive unverified separately from confirmed correct", () => {
    const run = parseFixtureDateCorrection({
      run_id: "d-2", status: "SUCCEEDED", date: "2026-12-05", timezone: "Africa/Lagos", reused: false,
      result: {
        status: "COMPLETED",
        fixtures_examined: 10,
        awaiting_results_examined: 3,
        awaiting_results_resolved: 2,
        incorrectly_dated_identified: 2,
        relocated: 1,
        duplicates_consolidated: 1,
        missing_results_recovered: 0,
        statuses_corrected: 0,
        confirmed_correct: 5,
        inconclusive_unverified: 2,
        awaiting_evidence: 1,
        owner_intervention_required: 0,
        duration_ms: 800,
        relocations: [],
        unresolved_cases: [],
        affected_dates: ["2026-12-05"],
        provider_errors: {},
        errors: [],
      },
    });
    expect(fixtureDateCorrectionMessage(run)).toBe(
      "10 examined · 2/3 awaiting results resolved · 2 wrong-day identified · 1 relocated · 1 consolidated · 5 confirmed correct · 2 unverified · 1 awaiting evidence · 0.8 s",
    );
  });

  it("reports running, failed and invalid runs safely", () => {
    expect(fixtureDateCorrectionMessage(parseFixtureDateCorrection({ run_id: "d", status: "RUNNING", date: "2026-12-08", timezone: "UTC", reused: true }))).toMatch(/already being checked/);
    expect(fixtureDateCorrectionMessage(parseFixtureDateCorrection({ run_id: "d", status: "FAILED", date: "2026-12-08", timezone: "UTC" }))).toMatch(/could not finish/);
    expect(() => parseFixtureDateCorrection({ status: "SUCCEEDED" })).toThrow();
  });
});
