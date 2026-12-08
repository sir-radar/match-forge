import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";
import { BulkApprove, CorrectType, FindTeam, LinkButtons, ReviewButtons } from "@/components/rivalries/rivalry-actions";

const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }) }));

const unlocked = new Date(Date.now() + 3_600_000).toISOString();
const body = (index = 0) => JSON.parse(String(vi.mocked(fetch).mock.calls[index][1]?.body));
const url = (index = 0) => String(vi.mocked(fetch).mock.calls[index][0]);

describe("rivalry one-click actions", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } })));
    vi.stubGlobal("confirm", vi.fn(() => true));
  });
  afterEach(() => { vi.unstubAllGlobals(); refresh.mockReset(); });

  it("approves with one click once owner actions are unlocked", async () => {
    render(<OwnerSessionProvider initialExpiry={unlocked}><ReviewButtons id="oriental-derby" name="Oriental derby" /></OwnerSessionProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(url()).toBe("/admin/api/rivalries/oriental-derby/actions");
    expect(body()).toEqual({ action: "approve" });
  });

  it("asks before rejecting and sends the confirmation", async () => {
    render(<OwnerSessionProvider initialExpiry={unlocked}><ReviewButtons id="lagos-derby" name="Lagos derby" /></OwnerSessionProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(window.confirm).toHaveBeenCalled();
    expect(body()).toEqual({ action: "reject", confirmed: true });
  });

  it("asks for the credential once while owner actions are locked", async () => {
    render(<OwnerSessionProvider initialExpiry={null}><LinkButtons clubKey="wikidata:Q1" teamId="t1" teamName="Sparta Praha" clubName="AC Sparta Prague" /></OwnerSessionProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Link" }));
    expect(screen.getByLabelText("Owner credential")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("links a suggested team and corrects a type", async () => {
    render(<OwnerSessionProvider initialExpiry={unlocked}>
      <LinkButtons clubKey="wikidata:Q1" teamId="t1" teamName="Sparta Praha" clubName="AC Sparta Prague" />
      <CorrectType id="texas-derby" current="SAME_CITY" />
    </OwnerSessionProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Link" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(body()).toEqual({ action: "bind", club_key: "wikidata:Q1", team_id: "t1" });
    expect(screen.getByRole("button", { name: "Save type" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Rivalry type"), { target: { value: "HISTORIC" } });
    fireEvent.click(screen.getByRole("button", { name: "Save type" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    expect(body(1)).toEqual({ action: "update", changes: { types: ["HISTORIC"] } });
  });

  it("bulk-approves only the listed cited rivalries", async () => {
    render(<OwnerSessionProvider initialExpiry={unlocked}><BulkApprove ids={["a", "b"]} /></OwnerSessionProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Approve all 2 with a cited source" }));
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(url()).toBe("/admin/api/rivalries/bulk");
    expect(body()).toEqual({ action: "approve", rivalry_ids: ["a", "b"], confirmed: true });
  });

  it("searches teams directly without triggering router.refresh and surfaces network errors", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ teams: [{ team_id: "t1", name: "Arsenal", country: "England", bound_club: null }] }), { status: 200 }))
      .mockRejectedValueOnce(new TypeError("Search unreachable")));
    render(<OwnerSessionProvider initialExpiry={unlocked}><FindTeam clubKey="wikidata:Q9617" clubName="Arsenal" /></OwnerSessionProvider>);
    const input = screen.getByLabelText("Find the team in MatchForge");
    fireEvent.change(input, { target: { value: "Arsenal" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/Arsenal · England/)).toBeInTheDocument();
    expect(refresh).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "Chelsea" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Search unreachable");
  });
});
