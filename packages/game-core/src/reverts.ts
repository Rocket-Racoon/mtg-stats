import type { Handler } from './handler-utils';
import type { GameState, ReducerErrorCode } from './types';

/*
 * Reverts (S-6.6.1, CONTRACT.md section 6.5). An `event_reverted` is resolved by the fold over the
 * log (`replay`), because a state does not keep the type of the event at `target_seq`. Pure.
 */

const NOT_REVERTIBLE_TYPES: ReadonlySet<string> = new Set([
  'game_created',
  'game_started',
  'game_ended',
]);

/**
 * The code that rejects the revert applied as `seq`, or null if it is accepted. `types` maps each
 * seq of the log before `seq` to its event type; a target it does not hold (every target, when
 * there is no log) is `not_revertible`.
 */
export function revertError(
  state: GameState,
  payload: unknown,
  seq: number,
  types: ReadonlyMap<number, string>,
): ReducerErrorCode | null {
  const target = (payload as { target_seq?: unknown }).target_seq;
  if (typeof target !== 'number' || !Number.isSafeInteger(target)) return 'invalid_payload';
  if (target < 1 || target >= seq) return 'invalid_payload';
  if (state.reverted.includes(target)) return 'already_reverted';
  const kind = types.get(target);
  if (kind === undefined || NOT_REVERTIBLE_TYPES.has(kind)) return 'not_revertible';
  // Once the game has started, what set it up is frozen: reverting it could void the start.
  for (const [at, type] of types) {
    if (type === 'game_started' && target < at) return 'not_revertible';
  }
  return null;
}

/**
 * The seqs excluded by the effective reverts (revert seq to target seq). A revert is effective
 * unless a later effective one targets it; a target is earlier than its revert, so one pass from
 * the latest revert down settles every one. `reverts` is filled in seq order.
 */
export function excludedSeqs(reverts: ReadonlyMap<number, number>): Set<number> {
  const excluded = new Set<number>();
  for (const [seq, target] of [...reverts].reverse()) {
    if (!excluded.has(seq)) excluded.add(target);
  }
  return excluded;
}

/** Without the log a revert has no effect, so `apply` alone always rejects it (6.5). */
export const eventReverted: Handler = (state, event, seq) => ({
  ok: false,
  error: { code: revertError(state, event.payload, seq, new Map()) ?? 'not_revertible' },
});
