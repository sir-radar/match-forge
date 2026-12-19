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

  it("does not forward browser cancellation to variable-duration backup operations", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ state: "READY" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    for (const path of ["backup/preview", "backup/destination/check", "backup"]) {
      const controller = new AbortController();
      const request = makeRequest(path, {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" },
        body: "{}",
      });
      Object.defineProperty(request, "signal", { value: controller.signal });
      controller.abort();
      const segments = path.split("/");
      const response = await POST(request, params(segments));
      expect(response.status).toBe(200);
      const init = fetchMock.mock.calls.at(-1)?.[1];
      expect(init?.signal).toBeUndefined();
    }
  });

  it("keeps caller cancellation for ordinary Admin mutations", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const request = makeRequest("resolution/preview", {
      method: "POST",
      headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" },
      body: "{}",
    });
    Object.defineProperty(request, "signal", { value: controller.signal });
    const response = await POST(request, params(["resolution", "preview"]));
    expect(response.status).toBe(200);
    expect(fetchMock.mock.calls[0]?.[1]?.signal).toBe(controller.signal);
  });

  it("explains an upstream socket reset without claiming the drive is disconnected", async () => {
    const error = new TypeError("fetch failed", { cause: Object.assign(new Error("socket hang up"), { code: "ECONNRESET" }) });
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => { throw error; }));
    const response = await POST(
      makeRequest("backup/preview", {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" },
        body: "{}",
      }),
      params(["backup", "preview"]),
    );
    expect(response.status).toBe(502);
    const body = (await response.json()) as { error?: string; code?: string };
    expect(body.code).toBe("network");
    expect(body.error).toContain("connection closed");
    expect(body.error).toContain("Go API logs");
    expect(body.error).not.toContain("external drive is disconnected");
  });

  it("admits external prediction day dismissal and restore routes", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ items: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const dismissed = await GET(
      makeRequest("external-predictions/dismissed?date=2026-12-17", {
        method: "GET",
        headers: { origin: "http://127.0.0.1:3000" },
      }),
      params(["external-predictions", "dismissed"]),
    );
    expect(dismissed.status).toBe(200);
    expect(fetchMock.mock.calls[0][0]).toBe("http://127.0.0.1:8080/v1/admin/external-predictions/dismissed?date=2026-12-17");

    const predId = "d9729086-b2cd-59fb-86a1-ac263c5e3672";
    const dismissRes = await POST(
      makeRequest(`external-predictions/${predId}/dismiss`, {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" },
        body: JSON.stringify({ date: "2026-12-17" }),
      }),
      params(["external-predictions", predId, "dismiss"]),
    );
    expect(dismissRes.status).toBe(200);
    expect(fetchMock.mock.calls[1][0]).toBe(`http://127.0.0.1:8080/v1/admin/external-predictions/${predId}/dismiss`);

    const restoreRes = await POST(
      makeRequest(`external-predictions/${predId}/restore`, {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" },
        body: JSON.stringify({ date: "2026-12-17" }),
      }),
      params(["external-predictions", predId, "restore"]),
    );
    expect(restoreRes.status).toBe(200);
    expect(fetchMock.mock.calls[2][0]).toBe(`http://127.0.0.1:8080/v1/admin/external-predictions/${predId}/restore`);
  });

  it("returns an import-specific timeout message for PredictZ HTML import", async () => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => {
      throw new DOMException("timed out", "TimeoutError");
    }));

    const res = await POST(
      makeRequest("external-sources/predictz/import-html", {
        method: "POST",
        headers: { origin: "http://127.0.0.1:3000", "content-type": "application/json" },
        body: JSON.stringify({ html: "<html></html>" }),
      }),
      params(["external-sources", "predictz", "import-html"]),
    );
    expect(res.status).toBe(504);
    const body = (await res.json()) as { error?: string };
    expect(body.error).toContain("PredictZ HTML import timed out");
  });
});
