import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { GET, POST } from "@/app/admin/api/[...path]/route";
import { OWNER_SESSION_COOKIE } from "@/lib/owner-session";

function makeRequest(
  path: string,
  init: { method?: string; headers?: Record<string, string>; body?: string; cookies?: Record<string, string> } = {},
) {
  const url = `http://127.0.0.1:3000/admin/api/${path}`;
  const req = new NextRequest(url, {
    method: init.method ?? "GET",
    headers: init.headers,
    body: init.body,
  });
  if (init.cookies) {
    for (const [k, v] of Object.entries(init.cookies)) {
      req.cookies.set(k, v);
    }
  }
  return req;
}

function params(segments: string[]) {
  return { params: Promise.resolve({ path: segments }) };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("admin api bridge route", () => {
  it("rejects cross-origin GET and unsupported paths", async () => {
    const forbidden = await GET(
      makeRequest("sync-runs", { headers: { origin: "https://evil.example" } }),
      params(["sync-runs"]),
    );
    expect(forbidden.status).toBe(403);

    const notFound = await GET(
      makeRequest("not-allowed", { headers: { origin: "http://127.0.0.1:3000" } }),
      params(["not-allowed"]),
    );
    expect(notFound.status).toBe(404);
  });

  it("forwards allowlisted GET requests and classifies timeout vs network errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 200 })));
    const okRes = await GET(
      makeRequest("sync-runs", { headers: { "sec-fetch-site": "same-origin" } }),
      params(["sync-runs"]),
    );
    expect(okRes.status).toBe(200);
    expect(await okRes.json()).toEqual({ ok: true });

    vi.stubGlobal("fetch", vi.fn(async () => { throw new DOMException("timed out", "TimeoutError"); }));
    const timeoutRes = await GET(
      makeRequest("sync-runs", { headers: { origin: "http://127.0.0.1:3000" } }),
      params(["sync-runs"]),
    );
    expect(timeoutRes.status).toBe(504);

    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("ECONNREFUSED"); }));
    const netRes = await GET(
      makeRequest("sync-runs", { headers: { origin: "http://127.0.0.1:3000" } }),
      params(["sync-runs"]),
    );
    expect(netRes.status).toBe(502);
  });

  it("enforces same-origin, allowlist, content-type, and body size limits on POST", async () => {
    const forbidden = await POST(
      makeRequest("resolution/preview", { method: "POST", headers: { "sec-fetch-site": "same-origin" }, body: "{}" }),
      params(["resolution", "preview"]),
    );
    expect(forbidden.status).toBe(403);

    const notFound = await POST(
      makeRequest("unknown/route", { method: "POST", headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" }, body: "{}" }),
      params(["unknown", "route"]),
    );
    expect(notFound.status).toBe(404);

    const badType = await POST(
      makeRequest("resolution/preview", { method: "POST", headers: { origin: "http://127.0.0.1:3000", "content-type": "text/plain" }, body: "{}" }),
      params(["resolution", "preview"]),
    );
    expect(badType.status).toBe(415);

    const tooBig = await POST(
      makeRequest("resolution/preview", { method: "POST", headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" }, body: "x".repeat(128 * 1024 + 1) }),
      params(["resolution", "preview"]),
    );
    expect(tooBig.status).toBe(413);
  });

  it("forwards authorization only for approvals and owner session cookie when permitted", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await POST(
      makeRequest("resolution/preview", {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json", authorization: "Bearer secret" },
        cookies: { [OWNER_SESSION_COOKIE]: "sess-123" },
        body: "{}",
      }),
      params(["resolution", "preview"]),
    );
    const previewHeaders = fetchMock.mock.calls[0][1]?.headers as Record<string, string>;
    expect(previewHeaders.Authorization).toBeUndefined();

    await POST(
      makeRequest("resolution/apply", {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json", authorization: "Bearer secret" },
        body: "{}",
      }),
      params(["resolution", "apply"]),
    );
    const applyHeaders = fetchMock.mock.calls[1][1]?.headers as Record<string, string>;
    expect(applyHeaders.Authorization).toBe("Bearer secret");
  });
});
