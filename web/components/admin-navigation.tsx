"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export function AdminNavigation() {
  const pathname = usePathname();
  return <nav aria-label="Admin navigation" className="resolution-nav">
    <Link prefetch={false} href="/admin/data-sync" aria-current={pathname === "/admin/data-sync" ? "page" : undefined}>Data Sync</Link>
    <Link prefetch={false} href="/admin/resolution" aria-current={pathname === "/admin/resolution" ? "page" : undefined}>Resolution Center</Link>
    <Link prefetch={false} href="/admin/external-sources" aria-current={pathname === "/admin/external-sources" ? "page" : undefined}>External Sources</Link>
    <Link prefetch={false} href="/admin/storage" aria-current={pathname === "/admin/storage" ? "page" : undefined}>Storage Management</Link>
    <Link prefetch={false} href="/admin/backup" aria-current={pathname === "/admin/backup" ? "page" : undefined}>Backup &amp; Recovery</Link>
  </nav>;
}
