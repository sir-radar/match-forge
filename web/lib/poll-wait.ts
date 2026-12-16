export function waitForPoll(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
  });
}

export async function followAsyncRun<T>(options: {
  signal: AbortSignal;
  rejoin: boolean;
  watchMs: number;
  pollDelayMs: (attempt: number) => number;
  begin: (signal: AbortSignal) => Promise<T | null>;
  poll: (run: T, signal: AbortSignal) => Promise<T>;
  isFinished: (run: T) => boolean;
  onStart?: () => void;
  onWatching: (run: T, initial: boolean) => void;
  onFinished: (run: T, fromRejoinInitial: boolean) => void;
  onTimeout: (run: T) => void;
  onError: (error: unknown) => void;
}): Promise<void> {
  if (!options.rejoin) options.onStart?.();
  try {
    let run = await options.begin(options.signal);
    if (run === null || options.signal.aborted) return;
    if (options.isFinished(run)) {
      options.onFinished(run, options.rejoin);
      return;
    }
    options.onWatching(run, true);
    const deadline = Date.now() + options.watchMs;
    for (let attempt = 0; !options.isFinished(run) && Date.now() < deadline && !options.signal.aborted; attempt += 1) {
      await waitForPoll(options.pollDelayMs(attempt), options.signal);
      if (options.signal.aborted) return;
      run = await options.poll(run, options.signal);
      if (options.isFinished(run)) {
        options.onFinished(run, false);
        return;
      }
      options.onWatching(run, false);
    }
    if (!options.signal.aborted && !options.isFinished(run)) {
      options.onTimeout(run);
    }
  } catch (error) {
    if (options.signal.aborted || options.rejoin) return;
    options.onError(error);
  }
}
