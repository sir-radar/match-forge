import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
const { DiscoveryLookup } = await import("./registry");

it("explains a degraded discovery run from its lookup summary", () => {
  render(<dl><DiscoveryLookup summary={{
    registry_nominated: 1, resume_at: "2026-11-22T12:00:00Z",
    lookup: { requests: 4, cache_hits: 10, found: 2, no_match: 3, action_api_names: 2, deferred: 1, failed: 2, stopped_reason: "SPARQL_RATE_LIMITED" },
  }} /></dl>);
  const text = screen.getByText(/requests/).textContent ?? "";
  expect(text).toContain("4 requests · 10 from cache · 2 found, 3 not on Wikidata");
  expect(text).toContain("2 via the Wikidata API");
  expect(text).toContain("1 nominated from admitted publishers");
  expect(text).toContain("3 waiting to retry");
  expect(text).toContain("stopped: sparql rate limited");
});

it("renders nothing for runs from builds without lookup diagnostics", () => {
  const { container } = render(<dl><DiscoveryLookup summary={{ nominated_count: 2 }} /></dl>);
  expect(container.textContent).toBe("");
});
