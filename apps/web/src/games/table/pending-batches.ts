/** The uncommitted batches on screen (S-6.4.3), so that "Undo" can discard them (S-6.6.3). */
const pending = new Set<() => void>();
const listeners = new Set<() => void>();
const changed = () => {
  for (const listener of listeners) listener();
};

export function subscribePending(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Returns the function that removes it again. */
export function trackPending(cancel: () => void): () => void {
  pending.add(cancel);
  changed();
  return () => {
    if (pending.delete(cancel)) changed();
  };
}

export const hasPending = () => pending.size > 0;

/** True if there was anything to discard. */
export function discardPending(): boolean {
  const cancels = [...pending];
  pending.clear();
  changed();
  for (const cancel of cancels) cancel();
  return cancels.length > 0;
}
