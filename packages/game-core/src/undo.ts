/**
 * What a client may offer to revert (S-6.6.3). It mirrors the server's rules (S-6.6.2,
 * `revert_refusal`), which stay the authority.
 *
 * `history` is an unbroken run of stored events, in `seq` order, up to the state's last one.
 * Nothing is offered from a history that ends anywhere else.
 */

import type { RoomRole } from './socket-messages';
import { UNDO_WINDOW_GAME, UNDO_WINDOW_OWN, type EventEnvelope, type GameState } from './types';

export interface UndoActor {
  role: RoomRole | null;
  /** The caller's player id, null when not known. */
  playerId: string | null;
}

const NEVER = new Set(['game_created', 'game_started', 'game_ended']);
/** These also write the server's seat rows, which a revert would not undo. */
const SEAT_ROWS = new Set(['seat_joined', 'seat_left']);

const targetOf = (event: EventEnvelope) => (event.payload as { target_seq: number }).target_seq;

export function canRevert(
  state: GameState,
  history: readonly EventEnvelope[],
  { role, playerId }: UndoActor,
  seq: number,
): boolean {
  if (role !== 'host' && role !== 'player') return false;
  if (history.at(-1)?.seq !== state.last_seq) return false;
  if (state.phase === 'finished' || state.phase === 'abandoned') return false;
  if (state.reverted.includes(seq)) return false;
  const bySeq = new Map(history.map((e) => [e.seq!, e]));
  const target = bySeq.get(seq);
  if (!target || NEVER.has(target.type)) return false;
  // Once the game has started, what set it up is frozen.
  if (history.some((e) => e.type === 'game_started' && e.seq! > seq)) return false;
  // A revert of a revert (a redo) is judged as one of the original event.
  let original: EventEnvelope | undefined = target;
  while (original?.type === 'event_reverted') original = bySeq.get(targetOf(original));
  if (!original || SEAT_ROWS.has(original.type)) return false;
  const mine = (e: EventEnvelope) => playerId !== null && e.actor.player_id === playerId;
  if (role !== 'host' && !mine(original)) return false;
  const counted = history.filter((e) => e.type !== 'event_reverted');
  const allowed = counted.filter(mine).slice(-UNDO_WINDOW_OWN);
  if (role === 'host') allowed.push(...counted.slice(-UNDO_WINDOW_GAME));
  return allowed.some((e) => e.seq === original.seq);
}

/** The seq "Undo" reverts: the caller's latest event still in effect, or null. */
export function undoTarget(
  state: GameState,
  history: readonly EventEnvelope[],
  who: UndoActor,
): number | null {
  if (who.playerId === null || history.at(-1)?.seq !== state.last_seq) return null;
  for (let i = history.length - 1; i >= 0; i -= 1) {
    const event = history[i]!;
    const seq = event.seq!;
    if (event.actor.player_id !== who.playerId || event.type === 'event_reverted') continue;
    if (!state.voided.includes(seq) && canRevert(state, history, who, seq)) return seq;
  }
  return null;
}

/** The revert that currently excludes `seq`, or null if the event is in effect. */
export function revertOf(
  state: GameState,
  history: readonly EventEnvelope[],
  seq: number,
): EventEnvelope | null {
  if (!state.reverted.includes(seq)) return null;
  return (
    [...history]
      .reverse()
      .find(
        (e) =>
          e.type === 'event_reverted' && targetOf(e) === seq && !state.reverted.includes(e.seq!),
      ) ?? null
  );
}
