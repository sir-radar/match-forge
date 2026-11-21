// @vitest-environment node
import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

const { POST } = await import("@/app/admin/api/approval-handoff/route");

const token = "4102444800.abc." + "0".repeat(64);
const code = "cd".repeat(32);

function post(origin: string | null, cookie?: string, pr?: string) {
  const headers = new Headers({ "Content-Type": "application/x-www-form-urlencoded" });
  if (origin) headers.set("Origin", origin);
  if (cookie) headers.set("Cookie", `mf_owner_session=${cookie}`);
  return POST(new NextRequest("http://127.0.0.1:3000/admin/api/approval-handoff", {
    method: "POST", headers, body: pr ? `pr=${pr}` : "",
  }));
}

afterEach(() => vi.unstubAllGlobals());

describe("approval handoff route", () => {
  it("rejects cross-site form posts before reading the session", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect((await post("https://evil.test", token)).status).toBe(403);
    expect((await post(null, token)).status).toBe(403);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("sends a locked Admin back with an explanation", async () => {
    const response = await post("http://127.0.0.1:3000");
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe("http://127.0.0.1:3000/admin/approvals?handoff=locked");
  });

  it("redirects to the protected origin with only a one-time code", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ code }), { status: 200 })));
    const response = await post("http://127.0.0.1:3000", token, "427");
    expect(response.status).toBe(303);
    const location = response.headers.get("location") ?? "";
    expect(location).toBe(`https://localhost:8443/admin/approvals/session?code=${code}&pr=427`);
    expect(location).not.toContain(token);
    expect(response.headers.get("referrer-policy")).toBe("no-referrer");
  });

  it("explains a stopped approval service instead of a blank failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } })));
    const response = await post("http://127.0.0.1:3000", token);
    expect(response.headers.get("location")).toBe("http://127.0.0.1:3000/admin/approvals?handoff=unconfigured");
  });
});
