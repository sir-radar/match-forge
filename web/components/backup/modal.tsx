"use client";

import { useEffect, useRef, type ReactNode } from "react";

/** A native dialog: the browser keeps focus inside, closes it on Escape and restores focus. */
export function Modal({ title, onClose, side = false, children }: { title: string; onClose: () => void; side?: boolean; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const before = document.activeElement;
    if (!dialog.current?.open) dialog.current?.showModal();
    // A dialog that is removed while open does not give the focus back by itself.
    return () => { if (before instanceof HTMLElement) before.focus(); };
  }, []);
  const place = side ? "my-0 mr-0 ml-auto h-dvh max-h-dvh w-full max-w-xl border-l" : "m-auto max-h-[90dvh] w-full max-w-lg rounded-sm border";
  return <dialog ref={dialog} aria-label={title} onClose={onClose}
    onMouseDown={(event) => { if (event.target === dialog.current) dialog.current.close(); }}
    className={`overflow-y-auto border-mf-highest bg-mf-container p-0 text-mf-ink backdrop:bg-black/60 ${place}`}>
    <div className="grid gap-5 p-5">
      <header className="flex items-center justify-between gap-4">
        <h2 className="text-lg font-semibold">{title}</h2>
        <button type="button" className="mf-button" onClick={() => dialog.current?.close()}>Close</button>
      </header>
      {children}
    </div>
  </dialog>;
}

export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div className="min-w-0"><dt className="mf-muted text-xs">{label}</dt><dd className="mt-0.5 text-sm wrap-anywhere">{children}</dd></div>;
}

export function Problem({ children }: { children: ReactNode }) {
  return children ? <p role="alert" className="text-sm text-mf-error">{children}</p> : null;
}
