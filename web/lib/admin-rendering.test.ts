// @vitest-environment node
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

// Admin convention (docs/frontend-engineering.md, section 7 "Admin pages"): every page is
// a Server Component that fetches its initial data on the server. Client
// islands may refresh, but a page never renders an empty shell and loads its
// first data in the browser.
const root = new URL("../app/admin/", import.meta.url).pathname;

function pages(directory: string): string[] {
  return readdirSync(directory).flatMap((name) => {
    const path = join(directory, name);
    if (statSync(path).isDirectory()) return name === "api" ? [] : pages(path);
    return name === "page.tsx" ? [path] : [];
  });
}

// Retired pages that only explain where a feature went (Issue #463) load no data.
const RETIRED = new Set(["approvals/page.tsx"]);

describe("Admin pages render on the server", () => {
  const files = pages(root);
  it("finds the Admin pages", () => expect(files.length).toBeGreaterThanOrEqual(4));
  for (const file of files) {
    const source = readFileSync(file, "utf8"), name = relative(root, file);
    if (RETIRED.has(name)) {
      it(`${name} is a static Server Component notice`, () => {
        expect(source).not.toMatch(/^\s*["']use client["']|fetch\(|admin-server|useEffect|useState/);
      });
      continue;
    }
    it(`${name} is a dynamic Server Component that awaits its data`, () => {
      expect(source).not.toMatch(/^\s*["']use client["']/);
      expect(source).toMatch(/export default async function/);
      expect(source).toMatch(/await /);
      expect(source).toMatch(/export const dynamic = "force-dynamic"/);
      expect(source).not.toMatch(/useEffect|useState|NEXT_PUBLIC_|ADMIN_CLI_TOKEN/);
    });
  }
  it("keeps the browser off the private API for Admin data", () => {
    const bridge = readFileSync(join(root, "api/[...path]/route.ts"), "utf8");
    expect(bridge).toMatch(/sameOrigin\(request, true\)/);
    expect(bridge).toMatch(/private, no-store/);
  });
});
