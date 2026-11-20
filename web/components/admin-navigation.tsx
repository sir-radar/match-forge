"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export function AdminNavigation() {
  const pathname = usePathname();
  return <nav aria-label="Admin navigation" className="resolution-nav">
    <Link href="/admin/data-sync" aria-current={pathname === "/admin/data-sync" ? "page" : undefined}>Data Sync</Link>
    <Link href="/admin/live-sync" aria-current={pathname === "/admin/live-sync" ? "page" : undefined}>Live Sync</Link>
    <Link href="/admin/resolution" aria-current={pathname === "/admin/resolution" ? "page" : undefined}>Resolution Center</Link>
    <Link href="/admin/market-readiness" aria-current={pathname === "/admin/market-readiness" ? "page" : undefined}>Market Readiness</Link>
    <Link href="/admin/external-sources" aria-current={pathname === "/admin/external-sources" ? "page" : undefined}>External Sources</Link>
    <Link href="/admin/rivalries" aria-current={pathname === "/admin/rivalries" ? "page" : undefined}>Derbies &amp; Rivalries</Link>
    <Link href="/admin/storage" aria-current={pathname === "/admin/storage" ? "page" : undefined}>Storage Management</Link>
    <Link href="/admin/backup" aria-current={pathname === "/admin/backup" ? "page" : undefined}>Backup &amp; Recovery</Link>
    <Link href="/admin/approvals" aria-current={pathname === "/admin/approvals" ? "page" : undefined}>Approvals</Link>
    <Link href="/admin/releases" aria-current={pathname === "/admin/releases" ? "page" : undefined}>Releases</Link>
  </nav>;
}
