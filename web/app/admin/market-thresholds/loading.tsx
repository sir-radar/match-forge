import { SectionLoading } from "@/components/resolution/section-state";

export default function Loading() {
  return (
    <div className="page sync-admin resolution-center space-y-4">
      <SectionLoading label="Loading market thresholds…" />
    </div>
  );
}
