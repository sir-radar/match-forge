"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const ITEMS = [
  { href: "/admin/providers", label: "Overview" },
  { href: "/admin/providers/coverage", label: "Coverage" },
  { href: "/admin/providers/conflicts", label: "Conflicts & Findings" },
  { href: "/admin/providers/incidents", label: "Incidents" },
  { href: "/admin/providers/remediation", label: "Remediation" },
  { href: "/admin/providers/history", label: "History" },
];

export function ProviderSubnav({ providerCode }: { providerCode?: string }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Provider Integrity sections" className="my-3 flex flex-wrap gap-2 border-b pb-2 text-xs">
      {ITEMS.map((item) => {
        const active = item.href === "/admin/providers" ? pathname === "/admin/providers" : pathname?.startsWith(item.href);
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={`rounded-sm px-2.5 py-1.5 ${active ? "bg-[var(--high)] font-medium text-[var(--primary)]" : "text-[var(--muted)] hover:bg-[var(--high)] hover:text-[var(--ink)]"}`}
          >
            {item.label}
          </Link>
        );
      })}
      {providerCode ? (
        <span className="ml-auto rounded-sm bg-[var(--high)] px-2.5 py-1.5 font-mono text-[var(--primary)]">
          Provider: {providerCode}
        </span>
      ) : null}
    </nav>
  );
}
