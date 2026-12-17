import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppShell } from "@/components/app-shell";

const navigation = vi.hoisted(() => ({ pathname: "/" }));
vi.mock("next/navigation", () => ({ usePathname: () => navigation.pathname }));

describe("AppShell back-to-top control", () => {
  beforeEach(() => {
    navigation.pathname = "/";
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
    vi.stubGlobal("scrollTo", vi.fn());
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false })));
  });

  afterEach(() => vi.unstubAllGlobals());

  it("appears after 300px on the landing page and returns focus to main", () => {
    const { unmount } = render(<AppShell><p>Landing content</p></AppShell>);
    expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

    Object.defineProperty(window, "scrollY", { configurable: true, value: 300 });
    act(() => window.dispatchEvent(new Event("scroll")));
    fireEvent.click(screen.getByRole("button", { name: "Back to top" }));

    expect(window.scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(document.activeElement).toBe(document.querySelector("main"));
    unmount();
  });

  it("uses instant scrolling for reduced motion and stays off other routes", () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true })));
    const landing = render(<AppShell><p>Landing content</p></AppShell>);
    Object.defineProperty(window, "scrollY", { configurable: true, value: 301 });
    act(() => window.dispatchEvent(new Event("scroll")));
    fireEvent.click(screen.getByRole("button", { name: "Back to top" }));
    expect(window.scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "auto" });
    landing.unmount();

    for (const route of ["/performance", "/admin/data-sync"]) {
      navigation.pathname = route;
      const other = render(<AppShell><p>Other content</p></AppShell>);
      act(() => window.dispatchEvent(new Event("scroll")));
      expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();
      other.unmount();
    }
  });

  it("shows Back to top on External Predictions routes after 300px, scrolls to top, and cleans up a single listener", () => {
    const routes = [
      "/predictions",
      "/predictions/btfstats",
      "/predictions/eaglepredict",
      "/predictions/predictz",
      "/predictions/soccervital",
      "/predictions/statarea",
    ];

    for (const route of routes) {
      navigation.pathname = route;
      Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
      const addSpy = vi.spyOn(window, "addEventListener");
      const removeSpy = vi.spyOn(window, "removeEventListener");

      const { unmount } = render(
        <AppShell>
          <main id="main" tabIndex={-1}>Predictions content</main>
        </AppShell>,
      );

      expect(addSpy.mock.calls.filter(([type]) => type === "scroll")).toHaveLength(1);
      expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

      Object.defineProperty(window, "scrollY", { configurable: true, value: 299 });
      act(() => window.dispatchEvent(new Event("scroll")));
      expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

      Object.defineProperty(window, "scrollY", { configurable: true, value: 300 });
      act(() => window.dispatchEvent(new Event("scroll")));
      fireEvent.click(screen.getByRole("button", { name: "Back to top" }));

      expect(window.scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
      expect(document.activeElement).toBe(document.querySelector("main"));

      unmount();
      expect(removeSpy.mock.calls.filter(([type]) => type === "scroll")).toHaveLength(1);
      addSpy.mockRestore();
      removeSpy.mockRestore();
    }
  });

  it("shows Back to top on Recommended Bets after 300px, scrolls to top, and cleans up a single listener", () => {
    navigation.pathname = "/recommended";
    const addSpy = vi.spyOn(window, "addEventListener");
    const removeSpy = vi.spyOn(window, "removeEventListener");

    const { unmount } = render(<AppShell><p>Recommended content</p></AppShell>);

    expect(addSpy.mock.calls.filter(([type]) => type === "scroll")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

    Object.defineProperty(window, "scrollY", { configurable: true, value: 299 });
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();

    Object.defineProperty(window, "scrollY", { configurable: true, value: 300 });
    act(() => window.dispatchEvent(new Event("scroll")));
    fireEvent.click(screen.getByRole("button", { name: "Back to top" }));

    expect(window.scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(document.activeElement).toBe(document.querySelector("main"));

    unmount();
    expect(removeSpy.mock.calls.filter(([type]) => type === "scroll")).toHaveLength(1);
    addSpy.mockRestore();
    removeSpy.mockRestore();
  });

  it("removes its scroll listener on unmount", () => {
    const removeEventListener = vi.spyOn(window, "removeEventListener");
    const { unmount } = render(<AppShell><p>Landing content</p></AppShell>);
    unmount();
    expect(removeEventListener).toHaveBeenCalledWith("scroll", expect.any(Function));
  });

  it("exposes Recommended in primary and mobile navigation", () => {
    navigation.pathname = "/recommended";
    render(<AppShell><p>Recommended content</p></AppShell>);
    const links = screen.getAllByRole("link", { name: "Recommended" });
    expect(links.length).toBeGreaterThanOrEqual(1);
    expect(links[0]).toHaveAttribute("href", "/recommended");
    expect(links[0]).toHaveAttribute("aria-current", "page");
  });
});
