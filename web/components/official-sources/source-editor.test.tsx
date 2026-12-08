import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { parseWorkspace } from "@/lib/official-sources";
import { officialEditPlan, officialWorkspace } from "@/test-fixtures/official-sources";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
const { OwnerSessionProvider } = await import("@/components/external-sources/owner-actions");
const { SourceEditor } = await import("./source-editor");

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const WNL = "https://bhutanfootball.org/bob-bhutan-womens-national-league/";

function renderEditor(prefill: { url: string; role: string } | null = null, expiry: string | null = new Date(Date.now() + 60_000).toISOString()) {
  render(<OwnerSessionProvider initialExpiry={expiry}>
    <SourceEditor publisher="bhutan_ff" scope="womens_national_league" workspace={parseWorkspace(officialWorkspace)!}
      prefill={prefill} tables={[]} closeHref="/admin/data-sync/official-sources" />
  </OwnerSessionProvider>);
}

it("opens with the current values and keeps a prefilled suggestion as the new primary resource", () => {
  renderEditor({ url: WNL, role: "UNSPECIFIED" });
  expect(screen.getByLabelText("Resource 1 URL (HTTPS)")).toHaveValue(WNL);
  expect(screen.getByLabelText("Resource 2 URL (HTTPS)")).toHaveValue("https://bhutanfootball.org/category/bpl/");
  expect(screen.getAllByRole("radio", { name: "Primary" })[0]).toBeChecked();
  expect(screen.getByLabelText("Competition or scope name")).toHaveValue("Bhutan Women's National League");
});

it("previews through the edit endpoint with the opened revision, then saves exactly the previewed state", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ plan: officialEditPlan }))
    .mockResolvedValueOnce(Response.json({ plan: officialEditPlan, status: "INSPECTION_REQUIRED", revision: 2, run: { run_id: "run-9", status: "QUEUED" } }));
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("EventSource", class { addEventListener() {} close() {} });
  renderEditor();
  fireEvent.change(screen.getByLabelText("Resource 1 URL (HTTPS)"), { target: { value: WNL } });
  fireEvent.change(screen.getByLabelText("Purpose"), { target: { value: "STANDINGS" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  await waitFor(() => expect(screen.getByText(/revision 1 → 2/)).toBeInTheDocument());
  const [url, init] = fetch.mock.calls[0];
  expect(url).toBe("/admin/api/official-sources/bhutan_ff/womens_national_league/edit");
  expect(JSON.parse(init.body)).toMatchObject({ preview: true, revision: 1, state: { resources: [{ url: WNL, role: "STANDINGS", primary: true }] } });
  expect(screen.getByText(/The primary resource is marked Standings/)).toBeInTheDocument();
  expect(screen.getByText("Re-inspection starts after saving.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Save & inspect" }));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toMatchObject({ preview: false, revision: 1, state: officialEditPlan.state });
  await waitFor(() => expect(screen.getByText(/Saved as revision 2/)).toBeInTheDocument());
});

it("explains a stale revision instead of overwriting a newer edit", async () => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(Response.json({ plan: officialEditPlan }))
    .mockResolvedValueOnce(Response.json({ code: "stale_revision", current_revision: 3, error: "This source changed since you opened it (now revision 3)." }, { status: 409 })));
  renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save & inspect" }));
  expect(await screen.findByText(/changed since you opened it/)).toBeInTheDocument();
});

it("blocks saving when the preview reports a blocking issue", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json({ plan: { ...officialEditPlan, accepted: false,
    issues: [{ kind: "NETWORK", severity: "BLOCKING", message: "intranet.example resolves only to private or reserved addresses" }] } })));
  renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  expect(await screen.findByText(/resolves only to private/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save & inspect" })).toBeNull();
});

it("requires exactly one primary resource and rejects malformed mapping JSON before sending", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  renderEditor();
  fireEvent.change(screen.getByLabelText(/Mapping JSON/), { target: { value: "{not json" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  expect(await screen.findByText("The extraction mapping is not valid JSON")).toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Add resource" }));
  fireEvent.click(screen.getAllByRole("radio", { name: "Primary" })[1]);
  expect(screen.getAllByRole("radio", { name: "Primary" }).filter((radio) => (radio as HTMLInputElement).checked)).toHaveLength(1);
});

it("clears the saved banner when note is edited and reports competition search network failures", async () => {
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(Response.json({ plan: officialEditPlan }))
    .mockResolvedValueOnce(Response.json({ plan: officialEditPlan, status: "INSPECTION_REQUIRED", revision: 2, run: { run_id: "run-9", status: "QUEUED" } }))
    .mockRejectedValueOnce(new TypeError("Network offline"));
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("EventSource", class { addEventListener() {} close() {} });
  renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save & inspect" }));
  expect(await screen.findByText(/Saved as revision 2/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText(/Why are you changing this/), { target: { value: "Updated note" } });
  expect(screen.queryByText(/Saved as revision/)).toBeNull();

  fireEvent.change(screen.getByLabelText("Find a MatchForge competition"), { target: { value: "Premier" } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Network offline");
});
