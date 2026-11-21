import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApprovalRefresh } from "@/components/approval-refresh";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("@/hooks/use-live-events", () => ({ useCoalesced: (fn: () => void) => fn, useLiveScope: () => undefined }));

afterEach(() => vi.useRealTimers());

describe("ApprovalRefresh", () => {
  it("offers Load approvals as soon as the owner session expires, without a reload", () => {
    vi.useFakeTimers();
    const expiry = new Date(Date.now() + 60_000).toISOString();
    render(<OwnerSessionProvider initialExpiry={expiry}><ApprovalRefresh locked={false} /></OwnerSessionProvider>);
    expect(screen.getByRole("button", { name: "Refresh approval status" })).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(61_000); });
    expect(screen.getByRole("button", { name: "Load approvals" })).toBeInTheDocument();
  });

  it("asks for the owner credential when Load approvals is selected while locked", () => {
    render(<OwnerSessionProvider initialExpiry={null}><ApprovalRefresh locked /></OwnerSessionProvider>);
    act(() => { screen.getByRole("button", { name: "Load approvals" }).click(); });
    expect(screen.getByLabelText("Owner credential")).toHaveAttribute("type", "password");
    expect(screen.getByRole("button", { name: "Unlock & Load approvals" })).toBeDisabled();
  });
});
