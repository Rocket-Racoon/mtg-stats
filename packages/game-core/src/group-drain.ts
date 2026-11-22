import { eliminate } from './elimination';
import type { Elimination } from './elimination';
import { fail, field, isInt, isRunning, isSeatId, payloadOf, seatRefsError } from './handler-utils';
import type { Handler } from './handler-utils';

/*
 * Handler of S-6.1.7 (CONTRACT.md section 4.8): "each opponent loses N", with an optional gain of
 * the total, as one event. Pure: nothing here reads a clock, randomness or I/O (section 7).
 */

/** The largest `amount` of a `group_drain` (4.8). */
const MAX_AMOUNT = 999;

export const groupDrain: Handler = (state, event, seq) => {
  const payload = payloadOf(event);
  const source = field(payload, 'source_seat');
  const amount = field(payload, 'amount');
  const gain = field(payload, 'gain');
  if (!isSeatId(source) || !isInt(amount) || typeof gain !== 'boolean') {
    return fail('invalid_payload');
  }
  if (!isRunning(state)) return fail('invalid_phase');
  const refs = seatRefsError(state, [source]);
  if (refs !== null) return fail(refs);
  if (amount < 1 || amount > MAX_AMOUNT) return fail('invalid_amount');

  // Every seat still in the game other than the source, in ascending seat id (4.8). Eliminated
  // seats are skipped and their life is never read.
  const drained = state.seats
    .filter((s) => s.seat !== source && s.eliminated_at_seq === null)
    .sort((a, b) => a.seat - b.seat);
  // All or nothing: every number the event reads is checked before anything is built.
  for (const s of drained) {
    const life: unknown = s.life;
    if (!isInt(life) || !Number.isSafeInteger(life - amount)) return fail('invalid_amount');
  }
  const total = amount * drained.length;
  const sourceSeat = state.seats.find((s) => s.seat === source)!;
  const sourceLife: unknown = sourceSeat.life;
  if (gain && (!isInt(sourceLife) || !Number.isSafeInteger(sourceLife + total))) {
    return fail('invalid_amount');
  }

  const drainedIds = new Set(drained.map((s) => s.seat));
  const changed = {
    ...state,
    seats: state.seats.map((s) => {
      if (drainedIds.has(s.seat)) return { ...s, life: s.life - amount };
      if (gain && s.seat === source) return { ...s, life: s.life + total };
      return s;
    }),
  };
  // 4.5.2 precedence: this event changes life only, so `life` is the only reason that can fire.
  const entries: Elimination[] = changed.seats
    .filter((s) => drainedIds.has(s.seat) && s.life <= 0)
    .map((s) => ({ seat: s.seat, reason: 'life', by: source, cause: null }));
  const next = entries.length === 0 ? changed : eliminate(changed, seq, entries);
  return { ok: true, state: { ...next, last_seq: seq } };
};
