import { StorageManagement } from "@/components/storage-management";
import { adminGet } from "@/lib/admin-server";
import { parseInventory, parseOperations } from "@/lib/storage-management";

// Renders the storage inventory and operations on the server. When either read
// fails, the island loads them itself and shows its own retryable error. The
// inventory measures every worktree and can take longer than a page should
// wait, so the server gives up after 10 s and leaves it to the island.
const INVENTORY_WAIT_MS = 10_000;

export async function StorageManagementSection() {
  const [inventory, operations] = await Promise.all([
    adminGet("/v1/admin/storage/resources", parseInventory, INVENTORY_WAIT_MS),
    adminGet("/v1/admin/storage/operations", parseOperations, INVENTORY_WAIT_MS),
  ]);
  const initial = { ...(inventory.ok ? inventory.data : {}), ...(operations.ok ? { operations: operations.data } : {}) };
  return <StorageManagement initial={initial} />;
}
