import { eliminate } from './elimination';
import { fail, field, isInt, isRunning, isSeatId, payloadOf, seatRefsError } from './handler-utils';
import type { Handler } from './handler-utils';

/*
 * Handler of S-6.4.4 (CONTRACT.md section 4.11): one opponent loses N and the source gains N, as
 * one event. Pure: nothing here reads a clock, randomness or I/O (section 7).
 */

/** The largest `amount` of a `drain` (4.11). */
const MAX_AMOUNT = 999;

export const drain: Handler = (state, event, seq) => {
  const payload = payloadOf(event);
  const source = field(payload, 'source_seat');
  const target = field(payload, 'target_seat');
  const amount = field(payload, 'amount');
  if (!isSeatId(source) || !isSeatId(target) || source === target || !isInt(amount)) {
    return fail('invalid_payload');
  }
  if (!isRunning(state)) return fail('invalid_phase');
  const refs = seatRefsError(state, [source, target]);
  if (refs !== null) return fail(refs);
  if (amount < 1 || amount > MAX_AMOUNT) return fail('invalid_amount');

  // All or nothing: both lives are checked before anything is built.
  const sourceLife: unknown = state.seats.find((s) => s.seat === source)!.life;
  const targetLife: unknown = state.seats.find((s) => s.seat === target)!.life;
  if (!isInt(targetLife) || !Number.isSafeInteger(targetLife - amount)) {
    return fail('invalid_amount');
  }
  if (!isInt(sourceLife) || !Number.isSafeInteger(sourceLife + amount)) {
    return fail('invalid_amount');
  }

  const changed = {
    ...state,
    seats: state.seats.map((s) => {
      if (s.seat === target) return { ...s, life: targetLife - amount };
      if (s.seat === source) return { ...s, life: sourceLife + amount };
      return s;
    }),
  };
  const next =
    targetLife - amount <= 0
      ? eliminate(changed, seq, [{ seat: target, reason: 'life', by: source, cause: null }])
      : changed;
  return { ok: true, state: { ...next, last_seq: seq } };
};
