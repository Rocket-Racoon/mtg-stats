import { undoTarget, type Rejection, type RoomRole, type UndoActor } from '@mtg-stats/game-core';
import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import type { LiveGame } from '../useLiveGame';
import { discardPending, hasPending, subscribePending } from './pending-batches';

const TOO_OLD = 'That is too far back to undo.';

function refusalText(code: Rejection['code'], host: boolean): string {
  if (code === 'undo_window_expired') {
    return host ? `${TOO_OLD} Fix the value with a host correction instead.` : TOO_OLD;
  }
  if (code === 'forbidden') return 'You can only undo your own actions.';
  if (code === 'already_reverted') return 'That was already undone.';
  if (code === 'not_revertible') return 'That action cannot be undone.';
  return 'The undo was not accepted.';
}

/** Undo, the Ctrl/Cmd+Z shortcut and "Revert" (S-6.6.3). */
export function useUndo(
  live: LiveGame,
  role: RoomRole | null,
  dialogOpen: boolean,
  onRefused: () => void,
) {
  const { submit, confirmed, history, pendingCount, presence } = live;
  const seated = confirmed?.seats.find((s) => s.seat === live.seat)?.player_id ?? null;
  // A host without a seat is known only from who is connected.
  const hosting = presence.find((p) => p.role === 'host')?.player_id ?? null;
  const who: UndoActor = { role, playerId: seated ?? (role === 'host' ? hosting : null) };
  // An action still on its way has no seq yet: "the latest" would be the one before it.
  const target = confirmed && pendingCount === 0 ? undoTarget(confirmed, history, who) : null;
  const batching = useSyncExternalStore(subscribePending, hasPending);
  /** The reverts sent from here, to word their refusal. */
  const sent = useRef(new Set<string>());

  const revert = useCallback(
    (seq: number) => {
      const result = submit({ type: 'event_reverted', payload: { target_seq: seq } });
      if (result.ok) sent.current.add(result.eventId);
      else onRefused();
    },
    [submit, onRefused],
  );
  const run = useCallback(() => {
    if (!discardPending() && target !== null) revert(target);
  }, [target, revert]);

  // The shortcut is for play only; the button covers the rest.
  const phase = confirmed?.phase;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
      if (event.key.toLowerCase() !== 'z' || dialogOpen || phase !== 'active') return;
      // A text field keeps its own undo.
      const el = event.target as Element;
      if (el.closest?.('input, textarea, select, [contenteditable], dialog, [role="dialog"]')) {
        return;
      }
      event.preventDefault();
      // A held key must not walk back through the game.
      if (!event.repeat) run();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [dialogOpen, phase, run]);

  /** What to say when the server refused one of these reverts; null for any other refusal. */
  const refusalOf = useCallback(
    (rejection: Rejection) =>
      sent.current.delete(rejection.eventId) ? refusalText(rejection.code, role === 'host') : null,
    [role],
  );

  return { who, run, revert, refusalOf, available: batching || target !== null };
}
