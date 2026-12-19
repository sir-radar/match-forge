import { ResourceLoading } from "@/components/resource-state";

export default function Loading() {
  return <div className="page"><ResourceLoading label="Loading external predictions…" /></div>;
}
