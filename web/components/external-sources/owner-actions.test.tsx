import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { committedChange, FakeEventSource } from "@/test-utils/fake-event-source";

vi.mock("next/navigation", () => ({ useRouter: () => router }));
const router = { refresh: vi.fn() };
vi.stubGlobal("EventSource", FakeEventSource);
const { ActionButton, JobProgress, OwnerSessionProvider, SourceActionError } = await import("./owner-actions");

afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

it("keeps the latest source status and retries the failed run by ID without polling", async () => {
  vi.useFakeTimers();
  const date = "2026-11-17T06:00:00Z";
  const run = { run_id: "first", sync_type: "EXTERNAL_PREDICTIONS", requested_at: date, requested_date: null,
    started_at: date, finished_at: null, parameters: { source: "sample" }, summary: {}, error_message: null, log_path: null };
  let finishInitial!: (response: Response) => void;
  const initial = new Promise<Response>((resolve) => { finishInitial = resolve; });
  const fetch = vi.fn().mockReturnValueOnce(initial).mockResolvedValueOnce(Response.json({
    ...run, status: "FAILED", finished_at: date, error_message: "Website unavailable",
  })).mockResolvedValueOnce(Response.json({ run_id: "second", status: "QUEUED" }))
    .mockResolvedValueOnce(Response.json({ ...run, run_id: "second", status: "QUEUED" }));
  vi.stubGlobal("fetch", fetch);
  render(<OwnerSessionProvider initialExpiry={new Date(Date.now() + 60_000).toISOString()}>
    <JobProgress runId="first" initial={{ status: "RUNNING" }} retryable />
  </OwnerSessionProvider>);
  await act(async () => { await vi.advanceTimersByTimeAsync(10); });

  const emit = async (id: string, offset: number) => {
    await act(async () => {
      FakeEventSource.latest().emit("change", committedChange("admin:sync", offset, {
        entity_type: "sync_run", entity_id: id, changes: ["run_status"], invalidates: ["sync_run"],
        payload: { status: "FAILED", sync_type: "EXTERNAL_PREDICTIONS" },
      }));
      await vi.advanceTimersByTimeAsync(300);
    });
  };
  await emit("another-source", 1);
  expect(fetch).toHaveBeenCalledTimes(1);
  await emit("first", 2);
  expect(screen.getByText("Source job · Failed")).toBeInTheDocument();
  expect(screen.getByText("Website unavailable")).toBeInTheDocument();
  await act(async () => finishInitial(Response.json({ ...run, status: "QUEUED" })));
  expect(screen.getByText("Source job · Failed")).toBeInTheDocument();
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(fetch).toHaveBeenCalledTimes(2);

  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Retry source job" })); });
  expect(fetch).toHaveBeenNthCalledWith(3, "/admin/api/external-sources/runs/first/retry",
    expect.objectContaining({ method: "POST" }));
  expect(fetch).toHaveBeenNthCalledWith(4, "/admin/api/sync-runs/second", { cache: "no-store" });
});

it("unlocks inside an outer form without nesting forms or retaining plaintext credentials on failure", async () => {
  const outerSubmit = vi.fn((event: React.FormEvent) => event.preventDefault());
  const perform = vi.fn().mockRejectedValueOnce(new SourceActionError("Validation rejected", "owner_locked"));
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ expires_at: new Date(Date.now() + 60_000).toISOString() }, { status: 201 }));
  vi.stubGlobal("fetch", fetchMock);
  const { container } = render(
    <OwnerSessionProvider initialExpiry={null}>
      <form onSubmit={outerSubmit}>
        <ActionButton label="Save" owner perform={perform} />
      </form>
    </OwnerSessionProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  // Only the outer <form> exists; ActionButton never mounts a nested <form>.
  expect(container.querySelectorAll("form")).toHaveLength(1);
  const input = screen.getByLabelText("Owner credential");
  fireEvent.change(input, { target: { value: "top-secret" } });
  await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
  expect(outerSubmit).not.toHaveBeenCalled();
  expect(perform).toHaveBeenCalledTimes(1);
  expect(await screen.findByRole("alert")).toHaveTextContent("Validation rejected");
  expect(screen.getByLabelText("Owner credential")).toHaveValue("");
});
