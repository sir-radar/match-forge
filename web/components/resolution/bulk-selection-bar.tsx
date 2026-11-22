"use client";

// Shared selection controls for bulk approval. Selections persist across filters,
// sorting and pages; the bar says how many of them the current view hides.
export function BulkSelectionBar({ label, selected, hidden, limit, displayedEligible, onSelectDisplayed, onClear, onApprove }: {
  label: string; selected: number; hidden: number; limit: number; displayedEligible: number;
  onSelectDisplayed: () => void; onClear: () => void; onApprove: () => void;
}) {
  return <section aria-label={label} className="mf-notice flex flex-wrap items-center gap-2">
    <p role="status" aria-live="polite" className="mr-auto">
      <strong className="tabular-nums">{selected}</strong> selected
      {hidden > 0 && <> · <span className="tabular-nums">{hidden}</span> not shown by the current filters or page</>}
      {selected >= limit && <> · limit of {limit} reached</>}
    </p>
    <button type="button" className="mf-button" disabled={!displayedEligible || selected >= limit} onClick={onSelectDisplayed}>Select all displayed</button>
    <button type="button" className="mf-button" disabled={!selected} onClick={onClear}>Clear selection</button>
    <button type="button" className="mf-button mf-button-primary" disabled={!selected} onClick={onApprove}>Approve selected ({selected})</button>
  </section>;
}
