import type { AdminFailure } from "@/lib/admin-errors";
import { RetryButton } from "@/components/resolution/retry-button";

export function SectionFailure({ failure, what }: { failure: AdminFailure; what: string }) {
  return <div role="alert" className="mf-notice mf-notice-error">
    <strong>{what}: {failure.title}</strong>
    <p>{failure.message}</p>
    {failure.reference && <p className="mf-muted">Reference {failure.reference}</p>}
    {failure.retryable || failure.kind === "incompatible" ? <RetryButton /> : null}
  </div>;
}

export function EmptyMessage({ title, detail, children }: { title: string; detail?: string; children?: React.ReactNode }) {
  return <div role="status" className="mf-notice"><strong>{title}</strong>{detail && <p>{detail}</p>}{children}</div>;
}

export function SectionLoading({ label }: { label: string }) {
  return <div role="status" aria-live="polite" className="mf-notice mf-loading"><span className="skeleton" />{label}</div>;
}
