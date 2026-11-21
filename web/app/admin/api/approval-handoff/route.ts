import { NextResponse, type NextRequest } from "next/server";
import { ADMIN_ORIGIN, adminApprovalHandoff } from "@/lib/admin-server";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

// Opens the protected passkey page with the unlocked owner session. A plain
// form POST from Admin, so it works without client JavaScript; the Origin check
// is the CSRF defence. The session itself never appears in a URL: the protected
// origin receives it server to server and the browser only carries a
// single-use code that expires in 60 seconds.

// `origin` is the validated browser origin. Next rewrites 127.0.0.1 to
// localhost in nextUrl, which is another cookie host, so it is not used here.
function back(origin: string, reason: string) {
  const url = new URL("/admin/approvals", origin);
  url.searchParams.set("handoff", reason);
  return NextResponse.redirect(url, 303);
}

export async function POST(request: NextRequest) {
  const origin = request.headers.get("origin");
  if (origin === null || (origin !== ADMIN_ORIGIN && origin !== request.nextUrl.origin)) {
    return NextResponse.json({ error: "Same-origin Admin requests only", code: "forbidden" }, {
      status: 403, headers: { "Cache-Control": "private, no-store" },
    });
  }
  const form = await request.formData().catch(() => null);
  const raw = form?.get("pr");
  const pr = typeof raw === "string" && /^[1-9][0-9]{0,11}$/.test(raw) ? Number(raw) : undefined;
  const token = request.cookies.get(OWNER_SESSION_COOKIE)?.value;
  if (!ownerSessionExpiry(token)) return back(origin, token ? "expired" : "locked");
  const result = await adminApprovalHandoff(token, pr);
  if (result.kind !== "ok") return back(origin, result.kind);
  const response = NextResponse.redirect(result.location, 303);
  response.headers.set("Cache-Control", "private, no-store");
  response.headers.set("Referrer-Policy", "no-referrer");
  return response;
}
