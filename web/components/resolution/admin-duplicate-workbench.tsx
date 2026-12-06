"use client";

import { DuplicateSelectionProvider, DuplicateWorkbenchLauncher } from "@/components/fixture-duplicates";

// The owner's Mark as Duplicate workbench in the Resolution Center, for fixtures
// found by search rather than from a fixture page.
export function AdminDuplicateWorkbench() {
  return <DuplicateSelectionProvider><DuplicateWorkbenchLauncher /></DuplicateSelectionProvider>;
}
