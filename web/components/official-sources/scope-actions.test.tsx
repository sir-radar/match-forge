import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { parseOfficialScope } from "@/lib/official-sources";
import { officialScope } from "@/test-fixtures/official-sources";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
const { OwnerSessionProvider } = await import("@/components/external-sources/owner-actions");
const { ScopeActions } = await import("./scope-actions");

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function renderScope(expiry: string | null) {
  render(<OwnerSessionProvider initialExpiry={expiry}><ScopeActions scope={parseOfficialScope(officialScope)} /></OwnerSessionProvider>);
}

it("shows only actions the backend allows and explains blocked ones", () => {
  renderScope(null);
  expect(screen.getByRole("button", { name: "Inspect" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Admit" })).toBeNull();
  expect(screen.getByText(/Map the scope to a MatchForge competition first/)).toBeInTheDocument();
  expect(screen.getByText(/Only admitted scopes can be acquired/)).toBeInTheDocument();
});

it("sends the scope revision and starts inspection through the bridge", async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json({ status: "EXTRACTABLE", run: { run_id: "run-1", status: "QUEUED" } }, { status: 202 }));
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("EventSource", class { addEventListener() {} close() {} });
  renderScope(new Date(Date.now() + 60_000).toISOString());
  fireEvent.click(screen.getByRole("button", { name: "Inspect" }));
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  const [url, init] = fetch.mock.calls[0];
  expect(url).toBe("/admin/api/official-sources/example_fa/premier/actions");
  expect(JSON.parse(init.body)).toMatchObject({ action: "inspect", revision: 2 });
});

it("asks for the owner credential before an owner action when locked", () => {
  renderScope(null);
  fireEvent.click(screen.getByRole("button", { name: "Map competition" }));
  fireEvent.click(screen.getAllByRole("button", { name: "Map competition" }).at(-1)!);
  expect(screen.getByLabelText("Owner credential")).toBeInTheDocument();
});
