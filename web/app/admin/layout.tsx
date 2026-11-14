import type { ReactNode } from "react";
import { AdminNavigation } from "@/components/admin-navigation";

export default function Layout({ children }: { children: ReactNode }) {
  return <>
    <div className="page min-h-0! pb-0!"><AdminNavigation /></div>
    {children}
  </>;
}
