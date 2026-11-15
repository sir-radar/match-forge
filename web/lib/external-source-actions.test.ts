import { describe, expect, it } from "vitest";
import { attemptAction, describeIssue, interpretPerformance, primaryAction, secondaryActions, type SourceState } from "./external-source-actions";

const base: SourceState = {
  engine: "DECLARATIVE", lifecycle: "ACTIVE", approved_version: 1, candidate_version: 1,
  activation_ready: false, removable: false, last_collection_status: "ENABLED",
};

describe("primaryAction", () => {
  it.each<[Partial<SourceState>, string | null]>([
    [{}, "Pause"],
    [{ lifecycle: "PAUSED" }, "Resume"],
    [{ lifecycle: "PAUSED", approved_version: null }, "Complete Setup"],
    [{ lifecycle: "PAUSED", engine: "CUSTOM", approved_version: null }, "Resume"],
    [{ lifecycle: "DRAFT", approved_version: null, candidate_version: null }, "Complete Setup"],
    [{ lifecycle: "CONFIGURING", approved_version: null, activation_ready: true }, "Approve & Activate"],
    [{ candidate_version: 2, activation_ready: true }, "Approve & Activate"],
    [{ candidate_version: 2, last_collection_status: "PARSER_BROKEN" }, "Approve & Activate"],
    [{ last_collection_status: "PARSER_BROKEN" }, "Fix Mapping"],
    [{ engine: "CUSTOM", last_collection_status: "PARSER_BROKEN" }, "Retry Collection"],
    [{ last_collection_status: "TRANSPORT_FAILED" }, "Retry Collection"],
    [{ last_collection_status: "ROBOTS_DENIED" }, "Review Access"],
    [{ last_collection_status: "RATE_LIMITED" }, "Pause"],
    [{ lifecycle: "CUSTOM_ADAPTER_REQUIRED" }, "Custom Adapter Required"],
    [{ lifecycle: "RETIRED" }, "View History"],
    [{ engine: "MANUAL" }, null],
    [{ engine: "UNAVAILABLE", lifecycle: "PAUSED", approved_version: null }, "Complete Setup"],
  ])("%o → %s", (changes, label) => {
    expect(primaryAction({ ...base, ...changes })?.label ?? null).toBe(label);
  });

  it("offers removal only for unused drafts and never repeats the primary action", () => {
    expect(secondaryActions({ ...base, lifecycle: "DRAFT", removable: true }).map((item) => item.kind)).toEqual(["remove_draft"]);
    expect(secondaryActions({ ...base, lifecycle: "DRAFT", removable: false })).toEqual([]);
    expect(secondaryActions(base)).toEqual([]);
    expect(secondaryActions({ ...base, candidate_version: 2 }).map((item) => item.kind)).toEqual(["pause"]);
    expect(secondaryActions({ ...base, last_collection_status: "HTTP_ERROR" }).map((item) => item.kind)).toEqual(["pause"]);
  });
});

describe("issues and attempts", () => {
  it("separates empty and skipped results from failures", () => {
    expect(describeIssue("NO_PREDICTIONS")).toBeNull();
    expect(describeIssue("ENABLED")).toBeNull();
    expect(describeIssue("PARSER_BROKEN")?.title).toBe("Website layout changed");
    expect(describeIssue("RATE_LIMITED")?.category).toBe("rate_limited");
    expect(describeIssue("SOMETHING_NEW")?.category).toBe("unknown");
  });

  it("chooses the retry action beside an attempt", () => {
    expect(attemptAction({ status: "HTTP_ERROR", attempted: true, lifecycle: "ACTIVE" })?.kind).toBe("retry");
    expect(attemptAction({ status: "PARSER_BROKEN", attempted: true, lifecycle: "ACTIVE" })?.kind).toBe("fix_mapping");
    expect(attemptAction({ status: "ACCESS_DENIED", attempted: true, lifecycle: "ACTIVE" })?.kind).toBe("review_access");
    expect(attemptAction({ status: "ENABLED", attempted: true, lifecycle: "ACTIVE" })).toBeNull();
    expect(attemptAction({ status: "SOURCE_DISABLED", attempted: false, lifecycle: "PAUSED" })?.kind).toBe("resume");
    expect(attemptAction({ status: "NO_DATE_PAGE", attempted: false, lifecycle: "ACTIVE" })).toBeNull();
    expect(attemptAction({ status: "HTTP_ERROR", attempted: true, lifecycle: "RETIRED" })).toBeNull();
  });
});

describe("interpretPerformance", () => {
  const row = { tracked: 20, associated: 18, won: 0, lost: 0, pending: 0, retrospective: 0 };
  it("never calls a small sample reliable", () => {
    expect(interpretPerformance({ ...row, won: 7, lost: 1 })).toBe("Strong recent results, but only 8 eligible settled predictions; too few to judge.");
    expect(interpretPerformance({ ...row, won: 1, lost: 0 })).toContain("only 1 eligible settled prediction;");
  });
  it("explains low association, missing results and large samples", () => {
    expect(interpretPerformance({ ...row, associated: 4 })).toContain("fixture matching remains low");
    expect(interpretPerformance(row)).toBe("Not enough verified results to assess this source.");
    expect(interpretPerformance({ ...row, pending: 3 })).toContain("pending");
    expect(interpretPerformance({ ...row, tracked: 0 })).toBe("No predictions collected in this period.");
    expect(interpretPerformance({ ...row, tracked: 80, associated: 80, won: 40, lost: 20 })).toBe("Consistently strong over 60 settled predictions.");
    expect(interpretPerformance({ ...row, tracked: 80, associated: 80, won: 20, lost: 40 })).toContain("Below-average");
  });
});
