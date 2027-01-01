import { walkToNextSeat } from './handler-utils';
import type { EliminationReason, GameState, WinCondition } from './types';

/*
 * The elimination routine (CONTRACT.md 4.5.2). Every event that eliminates a seat calls it: the
 * life, concession and declared eliminations of S-6.1.3, commander damage (S-6.1.4), poison
 * (S-6.1.5) and later group events (S-6.1.7). Pure: nothing here reads a clock, randomness or I/O.
 */

/** One seat to eliminate, with the five elimination fields it gets (3.3), `at_seq` and round aside. */
export interface Elimination {
  seat: number;
  reason: EliminationReason;
  /** Seat that caused the elimination, or null. */
  by: number | null;
  /** The D5 code of a host `player_eliminated`, else null. */
  cause: WinCondition | null;
}

/**
 * The new holder of the monarch or the initiative (4.5.2, "Monarch and initiative"). `holder` is
 * the current one, `applied` the seats this call eliminated, `after` the state with them
 * eliminated. A holder that this call did not eliminate keeps it. One that it did eliminate gives
 * it to the active seat when that seat is still standing, otherwise to the next seat of 4.4.10's
 * walk, and to nobody (`null`) when no seat is left.
 */
function handOff(after: GameState, holder: number | null, applied: ReadonlySet<number>) {
  if (holder === null || !applied.has(holder)) return holder;
  // Nobody stands: checked first, so the answer never depends on what `order` holds (4.5.2 step 4).
  if (after.seats.every((s) => s.eliminated_at_seq !== null)) return null;
  const active = after.seats.find(
    (s) => s.seat === after.active_seat && s.eliminated_at_seq === null,
  );
  if (active !== undefined) return active.seat;
  return walkToNextSeat(after).next;
}

/**
 * Step 3 of 4.5.2: the provisional result after `applied` left `survivors` standing. With one seat
 * or none left the game is `ending`: the survivor is the provisional winner, or `no_winner` is set.
 * A result that already names the survivor is kept. With two or more left, only a requested winner
 * who is now out is withdrawn.
 */
function result(
  state: GameState,
  applied: ReadonlySet<number>,
  survivors: readonly number[],
): Partial<GameState> {
  const cleared = { win_condition: null, win_condition_note: '' };
  if (survivors.length > 1) {
    return state.winner_seat !== null && applied.has(state.winner_seat)
      ? { winner_seat: null, ...cleared }
      : {};
  }
  const survivor = survivors[0] ?? null;
  const ending: Partial<GameState> = { phase: 'ending', no_winner: survivor === null };
  if (survivor !== null && state.winner_seat === survivor) return ending;
  return { ...ending, winner_seat: survivor, ...cleared };
}

/**
 * The seats that share a draw (4.9), ascending; `[]` unless `no_winner`: the seats still standing,
 * or, when none is, the seats eliminated by the latest event.
 */
export function drawingSeats(state: GameState): number[] {
  if (!state.no_winner) return [];
  const standing = state.seats.filter((s) => s.eliminated_at_seq === null);
  if (standing.length > 0) return standing.map((s) => s.seat);
  const last = Math.max(...state.seats.map((s) => s.eliminated_at_seq ?? 0));
  return state.seats.filter((s) => s.eliminated_at_seq === last).map((s) => s.seat);
}

/**
 * Eliminate the given seats at `seq`, all at once, set the provisional result and hand off the
 * monarch and the initiative.
 *
 * - Entries naming a seat that is not at the table or is already eliminated are skipped, and a seat
 *   named twice takes its first entry. The callers check those cases first (`seat_eliminated`).
 * - Every applied seat gets the same `eliminated_at_seq` (`seq`) and `eliminated_round` (the state's
 *   `round`), plus its own reason, eliminator and cause.
 * - The provisional result follows who is left: `phase` becomes `ending` with one seat or none
 *   standing, and `no_winner` is `true` when none is.
 * - After that, a monarch or initiative holder among the applied seats passes to the active seat if
 *   it still stands, else to the next seat in turn order, else to `null` (nobody stands).
 *
 * Returns a new state. `last_seq` and every other key are left to the caller.
 */
export function eliminate(
  state: GameState,
  seq: number,
  eliminations: readonly Elimination[],
): GameState {
  const standing = new Set(
    state.seats.filter((s) => s.eliminated_at_seq === null).map((s) => s.seat),
  );
  const applied = new Map<number, Elimination>();
  for (const entry of eliminations) {
    if (standing.has(entry.seat) && !applied.has(entry.seat)) applied.set(entry.seat, entry);
  }
  if (applied.size === 0) return state;
  const seats = state.seats.map((s) => {
    const entry = applied.get(s.seat);
    if (entry === undefined) return s;
    return {
      ...s,
      elimination_reason: entry.reason,
      eliminated_by: entry.by,
      eliminated_at_seq: seq,
      eliminated_round: state.round,
      elimination_cause: entry.cause,
    };
  });
  const seatsOut: ReadonlySet<number> = new Set(applied.keys());
  const survivors = [...standing].filter((seat) => !seatsOut.has(seat));
  const after: GameState = { ...state, seats, ...result(state, seatsOut, survivors) };
  return {
    ...after,
    monarch: handOff(after, state.monarch, seatsOut),
    initiative: handOff(after, state.initiative, seatsOut),
  };
}
