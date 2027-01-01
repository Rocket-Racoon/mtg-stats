import type { SyncSnapshot } from '@mtg-stats/game-core';
import { useEffect, useState } from 'react';

/** A drop shorter than this is not worth mentioning. */
export const RECONNECTING_AFTER_MS = 2000;

/**
 * What to say about a lost connection to a game already on screen (S-6.3.6); empty while it is
 * fine, not yet established or closed for good.
 */
export function useConnectionNotice({
  status,
  state,
  pendingCount,
}: Pick<SyncSnapshot, 'status' | 'state' | 'pendingCount'>): string {
  const down = state !== null && (status === 'offline' || status === 'connecting');
  const [late, setLate] = useState(false);
  if (late && !down) setLate(false);
  useEffect(() => {
    if (!down) return;
    const timer = window.setTimeout(() => setLate(true), RECONNECTING_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [down]);
  if (!down) return '';
  if (pendingCount > 0) return 'Offline — changes will sync';
  return late ? 'Reconnecting…' : '';
}
