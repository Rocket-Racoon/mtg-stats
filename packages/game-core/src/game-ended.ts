import {
  fail,
  field,
  hasSeat,
  isGiven,
  isInt,
  isRecord,
  isSeatId,
  payloadOf,
} from './handler-utils';
import type { Handler } from './handler-utils';
import { MAX_SEATS, WIN_CONDITIONS } from './types';
import type { WinCondition } from './types';

/*
 * Handler of S-6.7.3 (CONTRACT.md section 4.10): the host confirms the results. Pure: nothing here
 * reads a clock, randomness or I/O (section 7).
 */

interface Ranked {
  seat: number;
  placement: number;
  result: 'win' | 'loss' | 'draw';
}

/** The largest `round_count` of a summary: what the server's result column holds. */
const MAX_ROUND_COUNT = 2 ** 31 - 1;

/** Unicode `White_Space`, listed because `trim` and Python's `strip` differ. */
const BLANK = /^[\t\n\v\f\r \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$/;

function parseRanking(value: unknown): Ranked[] | null {
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_SEATS) return null;
  const ranking: Ranked[] = [];
  for (const item of value as unknown[]) {
    if (!isRecord(item)) return null;
    const seat = field(item, 'seat');
    const placement = field(item, 'placement');
    const result = field(item, 'result');
    if (!isSeatId(seat) || !isInt(placement)) return null;
    if (result !== 'win' && result !== 'loss' && result !== 'draw') return null;
    ranking.push({ seat, placement, result });
  }
  return new Set(ranking.map((r) => r.seat)).size === ranking.length ? ranking : null;
}

/** 1, 2, 3, 3, 5...: a placement is the previous one (a tie) or the seat's 1-based position. */
function isCompetitionRanking(ranking: readonly Ranked[]): boolean {
  const placements = ranking.map((r) => r.placement).sort((a, b) => a - b);
  return placements.every(
    (placement, i) => placement === i + 1 || (i > 0 && placement === placements[i - 1]),
  );
}

export const gameEnded: Handler = (state, event, seq) => {
  const summary = field(payloadOf(event), 'summary');
  if (!isRecord(summary)) return fail('invalid_payload');
  const draw = field(summary, 'no_winner');
  const condition = field(summary, 'win_condition');
  const note = field(summary, 'win_condition_note');
  const rounds = field(summary, 'round_count');
  const ranking = parseRanking(field(summary, 'seats'));
  if (typeof draw !== 'boolean' || ranking === null) return fail('invalid_payload');
  if (isGiven(condition) && !(WIN_CONDITIONS as readonly unknown[]).includes(condition)) {
    return fail('invalid_payload');
  }
  if (isGiven(note) && typeof note !== 'string') return fail('invalid_payload');
  if (!isInt(rounds) || rounds < 1 || rounds > MAX_ROUND_COUNT) return fail('invalid_payload');
  const noted = typeof note === 'string' && note !== '';
  const first = ranking.filter((r) => r.placement === 1);
  if (
    !isCompetitionRanking(ranking) ||
    ranking.some((r) => r.placement !== 1 && r.result !== 'loss')
  ) {
    return fail('invalid_payload');
  }
  if (draw) {
    if (first.length < 2 || first.some((r) => r.result !== 'draw') || isGiven(condition) || noted) {
      return fail('invalid_payload');
    }
  } else if (
    first.length !== 1 ||
    first[0]!.result !== 'win' ||
    !isGiven(condition) ||
    (condition === 'other' && (typeof note !== 'string' || BLANK.test(note)))
  ) {
    return fail('invalid_payload');
  }
  if (state.phase !== 'ending') return fail('invalid_phase');
  if (ranking.some((r) => !hasSeat(state, r.seat))) return fail('unknown_seat');
  if (state.seats.some((s) => !ranking.some((r) => r.seat === s.seat))) {
    return fail('invalid_payload');
  }
  return {
    ok: true,
    state: {
      ...state,
      phase: 'finished',
      active_seat: null,
      no_winner: draw,
      winner_seat: ranking.find((r) => r.result === 'win')?.seat ?? null,
      win_condition: isGiven(condition) ? (condition as WinCondition) : null,
      win_condition_note: typeof note === 'string' ? note : '',
      round: rounds,
      last_seq: seq,
    },
  };
};
