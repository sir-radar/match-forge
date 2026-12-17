"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { Logo } from "@/components/logo";
import { Icon } from "@/components/icon";
import { BackToTop } from "@/components/back-to-top";
import { OperationalNotifications } from "@/components/operational-notifications";

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const current = (href: string) =>
    pathname === href
      ? ("page" as const)
      : (href === "/admin/data-sync" && pathname.startsWith("/admin/")) ||
          (href === "/predictions" && pathname.startsWith("/predictions/"))
        ? ("true" as const)
        : undefined;

  if (pathname === "/predictions" || pathname.startsWith("/predictions/")) {
    return (
      <div className="min-h-screen bg-mf-surface">
        <a className="skip-link" href="#main">Skip to content</a>
        <OperationalNotifications />
        {children}
        <BackToTop />
        <MobileNavigation pathname={pathname} />
      </div>
    );
  }

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="topbar">
        <Link href="/" className="brand-link"><Logo /></Link>
        <nav aria-label="Primary navigation">
          <Link href="/" aria-current={current("/")}>Matches</Link>
          <Link href="/recommended" aria-current={current("/recommended")}>Recommended</Link>
          <Link href="/performance" aria-current={current("/performance")}>Performance</Link>
          <Link href="/predictions" aria-current={current("/predictions")}>External predictions</Link>
          <Link prefetch={false} href="/admin/data-sync" aria-current={current("/admin/data-sync")}>Admin</Link>
        </nav>
        <div className="shell-tools">
          <label className="global-search" title="Global search is not exposed by the MVP API"><Icon name="search" /><span className="sr-only">Global search unavailable</span><input type="search" placeholder="Search unavailable" disabled /><kbd>Soon</kbd></label>
          <span className="timezone">{DISPLAY_TIME_ZONE}</span>
          <div className="feed-state">Stored forecasts</div>
          <Icon name="person" className="profile-mark" />
        </div>
      </header>
      <main id="main" tabIndex={-1}><OperationalNotifications />{children}</main>
      {(pathname === "/" || pathname === "/recommended" || pathname.startsWith("/recommended/")) && <BackToTop />}
      <MobileNavigation pathname={pathname} />
      <footer className="footer-note">
        MatchForge forecasts are independent probability estimates. No bookmaker odds, betting slips, or guarantees.
      </footer>
    </div>
  );
}

function MobileNavigation({ pathname }: { pathname: string }) {
  const current = (href: string) =>
    pathname === href
      ? ("page" as const)
      : (href === "/admin/data-sync" && pathname.startsWith("/admin/")) ||
          (href === "/predictions" && pathname.startsWith("/predictions/"))
        ? ("true" as const)
        : undefined;
  return (
      <nav className="mobile-nav" aria-label="Mobile navigation">
        <Link href="/" aria-current={current("/")}><Icon name="analytics" />Fixtures</Link>
        <Link href="/recommended" aria-current={current("/recommended")}><Icon name="verified" />Recommended</Link>
        <Link href="/performance" aria-current={current("/performance")}><Icon name="monitoring" />Performance</Link>
        <Link href="/predictions" aria-current={current("/predictions")}><Icon name="table" />Predictions</Link>
        <Link prefetch={false} href="/admin/data-sync" aria-current={current("/admin/data-sync")}><Icon name="science" />Admin</Link>
      </nav>
  );
}
