/**
 * Batches small steps into one change (S-6.4.3): five "+1" taps become one `+5`. The batch commits
 * after a quiet period, and can be committed early or discarded. Platform-agnostic: the timer comes
 * from the caller.
 */

export const DELTA_BATCH_MS = 1500;

/** The largest |delta| of a `life_changed` (CONTRACT.md 4.5.3). */
const MAX_DELTA = 999;

export interface DeltaBatcherOptions {
  /** Called with the net delta of a batch; never with 0. */
  commit(delta: number): void;
  /** Run `callback` after `ms`; returns a function that cancels it. */
  setTimer(callback: () => void, ms: number): () => void;
  delayMs?: number;
}

export interface DeltaBatcher {
  add(amount: number): void;
  /** Keep the batch open while a button is held down. */
  hold(): void;
  /** Restart the quiet period after `hold`. */
  release(): void;
  /** Commit the batch now. */
  flush(): void;
  /** Discard the batch. */
  cancel(): void;
  getDelta(): number;
  subscribe(listener: () => void): () => void;
}

export function createDeltaBatcher(options: DeltaBatcherOptions): DeltaBatcher {
  const { setTimer, delayMs = DELTA_BATCH_MS } = options;
  const listeners = new Set<() => void>();
  let delta = 0;
  let held = false;
  let cancelTimer: (() => void) | null = null;

  const stop = () => {
    cancelTimer?.();
    cancelTimer = null;
  };

  const set = (next: number) => {
    if (next === delta) return;
    delta = next;
    for (const listener of listeners) listener();
  };

  const flush = () => {
    stop();
    const net = delta;
    set(0);
    if (net !== 0) options.commit(net);
  };

  const schedule = () => {
    stop();
    if (!held && delta !== 0) cancelTimer = setTimer(flush, delayMs);
  };

  return {
    add(amount) {
      set(Math.max(-MAX_DELTA, Math.min(MAX_DELTA, delta + amount)));
      schedule();
    },
    hold() {
      held = true;
      stop();
    },
    release() {
      if (!held) return;
      held = false;
      schedule();
    },
    flush,
    cancel() {
      held = false;
      stop();
      set(0);
    },
    getDelta: () => delta,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
