"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const linkClass = "flex min-h-11 items-center justify-center rounded-sm px-1 py-2 text-center text-xs leading-tight text-[var(--muted)] hover:bg-[var(--high)] hover:text-[var(--ink)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)] aria-[current=page]:bg-[var(--high)] aria-[current=page]:text-[var(--primary)]";

export function AdminNavigation() {
  const pathname = usePathname();
  return <nav aria-label="Admin navigation" className="my-3 grid grid-cols-3 gap-1 md:grid-cols-6 xl:grid-cols-12">
    <Link className={linkClass} href="/admin/data-sync" aria-current={pathname === "/admin/data-sync" ? "page" : undefined}>Data Sync</Link>
    <Link className={linkClass} href="/admin/live-sync" aria-current={pathname === "/admin/live-sync" ? "page" : undefined}>Live Sync</Link>
    <Link className={linkClass} href="/admin/providers" aria-current={pathname?.startsWith("/admin/providers") ? "page" : undefined}>Providers</Link>
    <Link className={linkClass} href="/admin/provider-coverage" aria-current={pathname === "/admin/provider-coverage" ? "page" : undefined}>Provider Coverage &amp; Integrity</Link>
    <Link className={linkClass} href="/admin/resolution" aria-current={pathname === "/admin/resolution" ? "page" : undefined}>Resolution Center</Link>
    <Link className={linkClass} href="/admin/market-readiness" aria-current={pathname === "/admin/market-readiness" ? "page" : undefined}>Market Readiness</Link>
    <Link className={linkClass} href="/admin/market-thresholds" aria-current={pathname === "/admin/market-thresholds" ? "page" : undefined}>Market Thresholds</Link>
    <Link className={linkClass} href="/admin/external-sources" aria-current={pathname === "/admin/external-sources" ? "page" : undefined}>External Sources</Link>
    <Link className={linkClass} href="/admin/rivalries" aria-current={pathname === "/admin/rivalries" ? "page" : undefined}>Derbies &amp; Rivalries</Link>
    <Link className={linkClass} href="/admin/storage" aria-current={pathname === "/admin/storage" ? "page" : undefined}>Storage Management</Link>
    <Link className={linkClass} href="/admin/backup" aria-current={pathname === "/admin/backup" ? "page" : undefined}>Backup &amp; Recovery</Link>
    <Link className={linkClass} href="/admin/releases" aria-current={pathname === "/admin/releases" ? "page" : undefined}>Releases</Link>
  </nav>;
}
