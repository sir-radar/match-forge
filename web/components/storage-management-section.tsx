import { StorageManagement } from "@/components/storage-management";
import { adminGet } from "@/lib/admin-server";
import { parseInventory, parseOperations } from "@/lib/storage-management";

// Renders the storage inventory and operations on the server. When either read
// fails, the island loads them itself and shows its own retryable error.
export async function StorageManagementSection() {
  const [inventory, operations] = await Promise.all([
    adminGet("/v1/admin/storage/resources", parseInventory),
    adminGet("/v1/admin/storage/operations", parseOperations),
  ]);
  const initial = inventory.ok && operations.ok ? { ...inventory.data, operations: operations.data } : undefined;
  return <StorageManagement initial={initial} />;
}
