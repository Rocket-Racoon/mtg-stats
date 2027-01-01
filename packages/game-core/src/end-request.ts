import {
  fail,
  field,
  hasSeat,
  isEliminated,
  isGiven,
  isRunning,
  isSeatId,
  payloadOf,
} from './handler-utils';
import type { Handler } from './handler-utils';
import { WIN_CONDITIONS } from './types';
import type { WinCondition } from './types';

/*
 * Handler of S-6.7.1 (CONTRACT.md section 4.9): the host ends the game. Pure: nothing here reads a
 * clock, randomness or I/O (section 7).
 */

export const gameEndRequested: Handler = (state, event, seq) => {
  const payload = payloadOf(event);
  const draw = field(payload, 'no_winner');
  const winner = field(payload, 'winner_seat');
  const condition = field(payload, 'win_condition');
  const note = field(payload, 'win_condition_note');
  if (isGiven(draw) && typeof draw !== 'boolean') return fail('invalid_payload');
  if (isGiven(winner) && !isSeatId(winner)) return fail('invalid_payload');
  if (isGiven(condition) && !(WIN_CONDITIONS as readonly unknown[]).includes(condition)) {
    return fail('invalid_payload');
  }
  if (isGiven(note) && typeof note !== 'string') return fail('invalid_payload');
  const noted = typeof note === 'string' && note !== '';
  if (draw === true) {
    if (isGiven(winner) || isGiven(condition) || noted) return fail('invalid_payload');
  } else if (!isGiven(winner) || !isGiven(condition) || (condition === 'other' && !noted)) {
    return fail('invalid_payload');
  }
  if (!isRunning(state)) return fail('invalid_phase');
  if (isGiven(winner)) {
    if (!hasSeat(state, winner as number)) return fail('unknown_seat');
    if (isEliminated(state, winner as number)) return fail('seat_eliminated');
  }
  return {
    ok: true,
    state: {
      ...state,
      phase: 'ending',
      no_winner: draw === true,
      winner_seat: isGiven(winner) ? (winner as number) : null,
      win_condition: isGiven(condition) ? (condition as WinCondition) : null,
      win_condition_note: typeof note === 'string' ? note : '',
      last_seq: seq,
    },
  };
};
