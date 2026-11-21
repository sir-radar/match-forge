import { describe, expect, it } from "vitest";
import { parseApprovalStatus } from "./pr-approvals";

const example = {
  repository: "sir-radar/match-forge", risk: "HIGH", number: 383, title: "Example",
  state: "pending", author: "reviewer", head: "a".repeat(40), base: "b".repeat(40),
  gate: "Waiting for approval",
};

describe("approval status transport", () => {
  it("keeps the exact head, base, and gate status", () => {
    expect(parseApprovalStatus({ reviews: [example], shadow: true })).toMatchObject({
      reviews: [{ head: example.head, base: example.base, gate: example.gate }],
      shadow: true,
    });
  });

  it.each([
    { repository: "unexpected/repo" }, { number: "383" }, { state: "unknown" },
    { head: "short" }, { merge: "invalid" }, { gate: false }, { risk: "ROUTINE" },
  ])("rejects invalid approval data %o", (change) => {
    expect(() => parseApprovalStatus({ reviews: [{ ...example, ...change }], shadow: false }))
      .toThrow();
  });

  it("distinguishes a real empty queue from a malformed response", () => {
    expect(parseApprovalStatus({ reviews: [], shadow: false }).reviews).toEqual([]);
    expect(() => parseApprovalStatus({ reviews: null, shadow: false })).toThrow();
  });
});
