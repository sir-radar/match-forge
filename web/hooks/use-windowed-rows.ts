"use client";

import { useEffect, useRef, useState, type RefObject } from "react";

// Renders only the table rows near the viewport of a page that scrolls with the
// window. Spacer heights come from the average measured row height, so rows of
// different heights keep the scrollbar close to the full table. Below the
// threshold, or when every row is asked for, all rows render.

const THRESHOLD = 300;
const OVERSCAN = 30;
const NEAR_END = 60;

export type RowWindow = { start: number; end: number; before: number; after: number; windowed: boolean };

export function useWindowedRows(count: number, body: RefObject<HTMLTableSectionElement | null>, showAll: boolean, onNearEnd: () => void): RowWindow {
  const windowed = !showAll && count > THRESHOLD;
  const [range, setRange] = useState({ start: 0, end: Math.min(count, 120), height: 44 });
  const nearEnd = useRef(onNearEnd);
  useEffect(() => { nearEnd.current = onNearEnd; });

  useEffect(() => {
    const update = () => {
      const element = body.current;
      if (!element) return;
      if (!windowed) {
        const top = element.getBoundingClientRect().top;
        const last = Math.min(count, Math.ceil((window.innerHeight - top) / 44) + OVERSCAN);
        if (last >= count - NEAR_END) nearEnd.current();
        return;
      }
      const rows = [...element.querySelectorAll<HTMLTableRowElement>("tr[data-row]")];
      const measured = rows.reduce((sum, row) => sum + row.getBoundingClientRect().height, 0) / Math.max(rows.length, 1);
      const height = measured > 0 ? measured : 44;
      const top = element.getBoundingClientRect().top;
      const first = Math.max(0, Math.floor(-top / height) - OVERSCAN);
      const last = Math.min(count, Math.ceil((window.innerHeight - top) / height) + OVERSCAN);
      setRange((previous) => previous.start === first && previous.end === last && Math.abs(previous.height - height) < 1
        ? previous : { start: first, end: Math.max(first, last), height });
      if (last >= count - NEAR_END) nearEnd.current();
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => { window.removeEventListener("scroll", update); window.removeEventListener("resize", update); };
  }, [body, count, windowed]);

  if (!windowed) return { start: 0, end: count, before: 0, after: 0, windowed: false };
  const start = Math.min(range.start, count), end = Math.min(Math.max(range.end, start), count);
  return { start, end, before: start * range.height, after: (count - end) * range.height, windowed: true };
}
