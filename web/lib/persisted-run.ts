// Active Admin runs survive navigation. Storage failure must not stop a run.
export function storedRun(key: string, date: string): string | null {
  try { return (JSON.parse(window.sessionStorage.getItem(key) ?? "{}") as Record<string, string>)[date] ?? null; } catch { return null; }
}

export function rememberRun(key: string, date: string, runId: string): void {
  try {
    const runs = JSON.parse(window.sessionStorage.getItem(key) ?? "{}") as Record<string, string>;
    window.sessionStorage.setItem(key, JSON.stringify({ ...runs, [date]: runId }));
  } catch { /* Storage is optional. */ }
}

export function forgetRun(key: string, date: string): void {
  try {
    const runs = JSON.parse(window.sessionStorage.getItem(key) ?? "{}") as Record<string, string>;
    delete runs[date];
    window.sessionStorage.setItem(key, JSON.stringify(runs));
  } catch { /* Storage is optional. */ }
}
