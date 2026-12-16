import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { DELETE, POST } from "@/app/admin/api/owner-session/route";
import { OWNER_SESSION_COOKIE } from "@/lib/owner-session";

function makeReq(method: string, headers: Record<string, string> = {}, body?: string) {
  return new NextRequest("http://127.0.0.1:3000/admin/api/owner-session", { method, headers, body });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("owner-session route", () => {
  it("rejects cross-origin POST/DELETE and missing credentials", async () => {
    const crossPost = await POST(makeReq("POST", { origin: "https://evil.example" }, JSON.stringify({ credential: "x" })));
    expect(crossPost.status).toBe(403);

    const crossDelete = await DELETE(makeReq("DELETE", { origin: "https://evil.example" }));
    expect(crossDelete.status).toBe(403);

    const missingCred = await POST(makeReq("POST", { origin: "http://127.0.0.1:3000" }, JSON.stringify({})));
    expect(missingCred.status).toBe(400);
  });

  it("sets HttpOnly session cookie on valid exchange and clears it on DELETE", async () => {
    const futureExp = Math.floor(Date.now() / 1000) + 3600;
    const token = `${futureExp}.nonce123.${"a".repeat(64)}`;
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ token }), { status: 200 })));

    const ok = await POST(makeReq("POST", { origin: "http://127.0.0.1:3000" }, JSON.stringify({ credential: "owner-secret" })));
    expect(ok.status).toBe(201);
    const cookie = ok.cookies.get(OWNER_SESSION_COOKIE);
    expect(cookie?.value).toBe(token);
    expect(cookie?.httpOnly).toBe(true);

    const cleared = await DELETE(makeReq("DELETE", { origin: "http://127.0.0.1:3000" }));
    expect(cleared.status).toBe(200);
    expect(cleared.cookies.get(OWNER_SESSION_COOKIE)?.value).toBe("");
  });

  it("maps 403 and unconfigured owner credential errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "bad" }), { status: 403 })));
    const denied = await POST(makeReq("POST", { origin: "http://127.0.0.1:3000" }, JSON.stringify({ credential: "wrong" })));
    expect(denied.status).toBe(403);

    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ code: "owner_credential_unconfigured" }), { status: 500 })));
    const unconfigured = await POST(makeReq("POST", { origin: "http://127.0.0.1:3000" }, JSON.stringify({ credential: "x" })));
    expect(unconfigured.status).toBe(503);
  });
});
