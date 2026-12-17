// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { AdminRequestError } from "@/lib/admin-errors";
import { parseCaseDetail, parseOverview, parseResolutionPage, resolutionApi, resolutionViews } from "@/lib/resolution";

const page = { items: [{ case_key: "team:one", status: "UNRESOLVED", problem: "No proof.", next_step: "Verify team mapping" }], page: 1, page_size: 20, total: 1, counts: { UNRESOLVED: 1 }, groups: [] };
afterEach(() => vi.unstubAllGlobals());

describe("resolution contract", () => {
  it("rejects malformed identities, counts and pagination instead of showing them as empty", () => {
    expect(parseResolutionPage(page).items[0].next_step).toBe("Verify team mapping");
    for (const invalid of [{ ...page, counts: { UNRESOLVED: -1 } }, { ...page, items: [{}] }, { ...page, page: 0 }, { ...page, total: 2 }, { ...page, blockers: [false] }, { ...page, scope: false }, { ...page, groups: [{ count: 2 }] }]) expect(() => parseResolutionPage(invalid)).toThrow();
  });
  it("requires guidance and an exact evidence version on case details", () => {
    const guidance = { problem: "p", owner: "o", recommended: null, actions: [], missing_evidence: [], blockers: [], auto_recoverable: false, approval_required: false, expected_impact: "i", downstream: "d" };
    expect(parseCaseDetail({ case_key: "team:one", status: "VERIFIED", evidence_version: "a".repeat(64), guidance }, "team:one").guidance.owner).toBe("o");
    expect(() => parseCaseDetail({ case_key: "team:two", status: "VERIFIED", evidence_version: "a".repeat(64), guidance }, "team:one")).toThrow("case identity mismatch");
    expect(() => parseCaseDetail({ case_key: "team:one", status: "VERIFIED", evidence_version: "x", guidance }, "team:one")).toThrow();
  });
  it("keeps unavailable overview counts as unknown", () => {
    const overview = parseOverview({ generated_at: "2026-11-14T10:00:00Z", scope: "s", categories: [{ key: "k", label: "l", count: null, description: "d" }], priorities: [], errors: { fixtures: { code: "timeout", error: "slow", retryable: true } } });
    expect(overview.categories[0].count).toBeNull();
    expect(() => parseOverview({ generated_at: "invalid", scope: "s", categories: [], priorities: [], errors: {} })).toThrow("invalid overview timestamp");
    expect(parseOverview({ generated_at: "2026-11-14T10:00:00Z", scope: "s", categories: [], priorities: [], errors: {}, stale: { fixtures: { checked_at: "2026-11-14T09:59:00Z", code: "timeout", error: "slow", retryable: true } } }).stale).toEqual({ fixtures: { checked_at: "2026-11-14T09:59:00Z", code: "timeout" } });
    expect(() => parseOverview({ generated_at: "2026-11-14T10:00:00Z", scope: "s", categories: [], priorities: [], errors: {}, stale: { fixtures: { checked_at: "never", code: "timeout" } } })).toThrow("invalid stale section timestamp");
    expect(() => parseOverview({ generated_at: "x", scope: "s", categories: [], priorities: [{ priority: 1, tab: "nope", filters: {}, count: 1, title: "t", action: "a", why: "w" }], errors: {} })).toThrow("unknown tab");
  });
});

describe("browser transport", () => {
  it("keeps a malformed run ID inside its path segment", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(async () => new Response("{}", { status: 404 }));
    vi.stubGlobal("fetch", fetch);
    await resolutionApi.run("../releases").catch(() => undefined);
    expect(fetch.mock.calls[0][0]).toBe("/admin/api/sync-runs/..%2Freleases");
  });

  it("uses the same-origin bridge with cancellation and no caching", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(async () => new Response(JSON.stringify({ case_key: "team:one", status: "VERIFIED", evidence_version: "a".repeat(64), guidance: { problem: "p", owner: "o", recommended: null, actions: [], missing_evidence: [], blockers: [], expected_impact: "i", downstream: "d" } }), { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    const controller = new AbortController();
    await resolutionApi.detail("team:one", controller.signal);
    const [url, options] = fetch.mock.calls[0];
    expect(url).toBe("/admin/api/resolution/detail?case_key=team%3Aone");
    expect(options?.signal).toBe(controller.signal);
    expect(options?.cache).toBe("no-store");
    expect(options?.headers).not.toHaveProperty("Authorization");
  });
  it("classifies domain errors by their stable code", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "evidence or review changed; preview again before approval", code: "stale_decision", retryable: false }), { status: 409 })));
    const error = await resolutionApi.preview({ case_key: "team:one", action: "APPROVE", reason: "r" }).catch((cause: unknown) => cause);
    expect(error).toBeInstanceOf(AdminRequestError);
    expect((error as AdminRequestError).failure).toMatchObject({ kind: "stale", status: 409, retryable: false });
  });
  it("treats an invalid response shape as a release mismatch, not as data", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ items: [] }), { status: 200 })));
    const error = await resolutionApi.detail("team:one").catch((cause: unknown) => cause);
    expect((error as AdminRequestError).failure.kind).toBe("incompatible");
  });
  it("sends the owner credential only on approval", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(async () => new Response("{}", { status: 403 }));
    vi.stubGlobal("fetch", fetch);
    await resolutionApi.apply({ case_key: "team:one", action: "BLOCK", reason: "r", request_id: "x" }, "secret").catch(() => undefined);
    expect((fetch.mock.calls[0][1]?.headers as Record<string, string>).Authorization).toBe("Bearer secret");
  });
});

it("keeps the documented view names aligned with the client", () => {
  const specification = readFileSync(new URL("../../docs/api/openapi.yaml", import.meta.url), "utf8");
  const route = specification.split("  /v1/admin/resolution/{view}:")[1].split("\n  /v1/")[0];
  const views = route.match(/name: view.*enum: \[([^\]]+)\]/)![1].split(", ");
  // "deletions" has its own client (lib/fixture-deletion.ts), not a Resolution tab.
  expect(views.sort()).toEqual([...resolutionViews, "deletions", "detail", "overview"].sort());
});

it("exposes QUARANTINED filter and primary/secondary tab grouping", async () => {
  const { KNOWN_PROVIDERS, PRIMARY_TABS, QUARANTINED_STATUSES, SECONDARY_TABS, STATUS_OPTIONS, TABS } = await import("@/lib/resolution-url");
  expect(STATUS_OPTIONS.identity).toContain("QUARANTINED");
  expect(STATUS_OPTIONS.fixtures).toContain("QUARANTINED");
  expect(QUARANTINED_STATUSES.has("QUARANTINED")).toBe(true);
  expect(KNOWN_PROVIDERS.some((entry) => entry.value === "openfootball")).toBe(true);
  expect([...PRIMARY_TABS, ...SECONDARY_TABS]).toEqual(TABS);
});

it("parses recurrence KPI and worker health from overview", () => {
  const parsed = parseOverview({
    generated_at: "2026-12-17T10:00:00Z",
    scope: "all",
    categories: [],
    priorities: [],
    errors: {},
    recurrence: {
      window_days: 30,
      overall: { recurrence_count: 1, resolved_count: 10, recurrence_rate: 0.1, insufficient_history: false, target_rate: 0 },
      by_entity_type: {
        team: { recurrence_count: 1, resolved_count: 10, recurrence_rate: 0.1, insufficient_history: false },
        fixture: { recurrence_count: 0, resolved_count: 0, recurrence_rate: null, insufficient_history: true },
      },
      recent_recurrences: [
        {
          entity_type: "team",
          canonical_entity_key: "team-1",
          recreating_event_id: "fix-1",
          provider_code: "soccerway",
          original_resolution_ref: "team_merge:dec-1",
          recreating_operation: "soccerway_sync",
          root_cause: "absorbed_team_reused_in_fixture",
          detected_at: "2026-12-17T09:00:00Z",
        },
      ],
    },
    worker_health: {
      last_status: "SKIPPED_LOCKED",
      last_success_at: "2026-12-17T08:00:00Z",
      last_skipped_at: "2026-12-17T09:30:00Z",
      last_duration_ms: 42,
      runs_total: 2,
      failures_total: 0,
      skipped_locked_total: 1,
      remediated_total: 3,
      remaining_unresolved: 5,
      running: false,
    },
  });
  expect(parsed.recurrence?.overall.recurrence_rate).toBe(0.1);
  expect(parsed.recurrence?.by_entity_type.fixture.insufficient_history).toBe(true);
  expect(parsed.recurrence?.recent_recurrences).toHaveLength(1);
  expect(parsed.worker_health?.last_status).toBe("SKIPPED_LOCKED");
  expect(parsed.worker_health?.skipped_locked_total).toBe(1);
  expect(parsed.worker_health?.remaining_unresolved).toBe(5);
});
