// @vitest-environment node
import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GET } from "@/app/api/events/route";
import { parseCheckpoint, parseFixtureDay, parseProductEvent } from "@/lib/contracts";

afterEach(() => vi.unstubAllGlobals());

const origin = process.env.WEB_ORIGIN ?? "http://127.0.0.1:3000";

function request(query: string, headers: Record<string, string> = { "sec-fetch-site": "same-origin" }) {
  return new NextRequest(`${origin}/api/events?${query}`, { headers });
}

describe("live update bridge", () => {
  it("forwards same-origin public and Admin scopes to the matching stream without credentials", async () => {
    const upstream = vi.fn<typeof fetch>(async () => new Response("event: ready\ndata: {}\n\n", { headers: { "Content-Type": "text/event-stream" } }));
    vi.stubGlobal("fetch", upstream);
    const response = await GET(request(`scopes=fixtures:2026-11-15&checkpoint=${encodeURIComponent("v1;fixtures:2026-11-15=4")}`));
    expect(response.headers.get("content-type")).toBe("text/event-stream");
    expect(response.headers.get("cache-control")).toContain("no-store");
    const [publicUrl, init] = upstream.mock.calls[0];
    const target = new URL(String(publicUrl));
    expect(target.pathname).toBe("/v1/events");
    expect(target.searchParams.get("checkpoint")).toBe("v1;fixtures:2026-11-15=4");
    const headers = new Headers(init?.headers);
    expect(headers.get("authorization")).toBeNull();
    expect(headers.get("origin")).toBe(origin);
    await GET(request("scopes=admin:sync", { "sec-fetch-site": "same-origin", "last-event-id": "v1;admin:sync=9" }));
    const admin = new URL(String(upstream.mock.calls[1][0]));
    expect(admin.pathname).toBe("/v1/admin/events");
    expect(admin.searchParams.get("checkpoint")).toBe("v1;admin:sync=9");
  });

  it("refuses cross-site requests and malformed scopes or checkpoints before calling the API", async () => {
    const upstream = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", upstream);
    for (const [query, headers, status] of [
      ["scopes=reports", { origin: "http://evil.example" }, 403],
      ["scopes=reports", { "sec-fetch-site": "cross-site" }, 403],
      ["scopes=reports", {}, 403],
      ["scopes=teams", { "sec-fetch-site": "same-origin" }, 400],
      [`scopes=reports&checkpoint=${encodeURIComponent("v1;reports=1;token=abc")}`, { "sec-fetch-site": "same-origin" }, 400],
    ] as const) {
      expect((await GET(request(query, headers))).status).toBe(status);
    }
    expect(upstream).not.toHaveBeenCalled();
  });

  it("passes an unavailable stream through with its retry hint", async () => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => new Response('{"error":"too many"}', { status: 503, headers: { "Retry-After": "5" } })));
    const response = await GET(request("scopes=reports"));
    expect(response.status).toBe(503);
    expect(response.headers.get("retry-after")).toBe("5");
  });
});

describe("event contracts", () => {
  const event = { schema_version: 1, change_id: "c1", scope: "reports", offset: 3, entity_type: "report", entity_id: "r1", version: 2, previous_version: 1, changes: ["performance"], invalidates: ["performance", "added_in_v2"], payload: { home_score: null }, published_at: "2026-11-15T12:00:00Z" };
  it("keeps null payload values and drops unknown resource names", () => {
    expect(parseProductEvent(event)).toMatchObject({ invalidates: ["performance"], payload: { home_score: null } });
  });
  it("rejects other schema versions and invalid checkpoints", () => {
    expect(() => parseProductEvent({ ...event, schema_version: 2 })).toThrow();
    expect(() => parseCheckpoint("v1;reports=x")).toThrow();
    expect(parseCheckpoint("")).toBeNull();
    expect(parseFixtureDay({ date: "2026-11-15", groups: [] })).toEqual({ groups: [], checkpoint: null });
  });
});
