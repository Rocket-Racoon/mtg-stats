import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { canonicalJson } from './canonical-json';
import { activeGame, codeOf, make, run } from './lobby.test.helpers';
import { apply } from './reducer';
import { REDUCER_ERROR_CODES } from './types';
import type { EventEnvelope, GameState, Seat } from './types';

/**
 * Tests of `group_drain` (S-6.1.7, CONTRACT.md 4.8), written from the contract and the five
 * acceptance criteria. The shared vectors (`accept-group-drain-*`, `reject-group-drain-*`) are the
 * primary proof for what events can build; this file adds what a vector cannot: the `ending` and
 * the closed phases, a life that is not an integer on the source alone, the all-or-nothing rule on
 * a frozen state, the hand-off rows of 4.8, the fold without the event (criterion 5) and a
 * brute-force oracle written from the contract's words.
 *
 * The Python twin is `apps/api/app/games/tests/test_group_drain.py`: same cases, same numbers.
 */

const contract = readFileSync(new URL('../CONTRACT.md', import.meta.url), 'utf8');

const gd = (source: unknown, amount: unknown, gain: unknown): EventEnvelope =>
  make('group_drain', { source_seat: source, amount, gain });
const lc = (seat: number, delta: number): EventEnvelope => make('life_changed', { seat, delta });
const concede = (seat: number): EventEnvelope => make('player_conceded', { seat });
const monarch = (seat: number): EventEnvelope => make('monarch_set', { seat });
const initiative = (seat: number): EventEnvelope => make('initiative_set', { seat });
const pass = (): EventEnvelope => make('turn_passed');

const seatOf = (state: GameState, id: number): Seat => state.seats.find((s) => s.seat === id)!;
const lives = (state: GameState): number[] => state.seats.map((s) => s.life);
const withSeat = (state: GameState, id: number, changes: Partial<Seat>): GameState => ({
  ...state,
  seats: state.seats.map((s) => (s.seat === id ? { ...s, ...changes } : s)),
});
const outAt = (state: GameState, id: number, atSeq: number): GameState =>
  withSeat(state, id, {
    elimination_reason: 'concession',
    eliminated_by: null,
    eliminated_at_seq: atSeq,
    eliminated_round: 1,
  });
const inGame = (state: GameState): number[] =>
  state.seats.filter((s) => s.eliminated_at_seq === null).map((s) => s.seat);

function deepFreeze<T>(value: T): T {
  if (typeof value === 'object' && value !== null && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const child of Object.values(value)) deepFreeze(child);
  }
  return value;
}

describe('the five criteria, with hand-derived numbers', () => {
  it('criterion 1: 4 seats at 40, {1, 3, true} gives 49, 37, 37, 37; gain false keeps seat 1 at 40', () => {
    const before = activeGame(4);
    expect(lives(run(before, gd(1, 3, true)))).toEqual([49, 37, 37, 37]);
    expect(lives(run(before, gd(1, 3, false)))).toEqual([40, 37, 37, 37]);
  });

  it('criterion 2: seat 4 eliminated, the same drain gives seats 2 and 3 at 37 and seat 1 at 46', () => {
    const after = run(activeGame(4), concede(4), gd(1, 3, true));
    expect(lives(after)).toEqual([46, 37, 37, 40]);
    expect(seatOf(after, 4)).toMatchObject({
      elimination_reason: 'concession',
      eliminated_at_seq: 6,
    });
  });

  it('criterion 3: seats 2 and 3 at 2 life are both eliminated by seat 1 at the same seq', () => {
    const after = run(activeGame(4), concede(4), lc(2, -38), lc(3, -38), gd(1, 3, true));
    for (const id of [2, 3]) {
      expect(seatOf(after, id)).toMatchObject({
        life: -1,
        elimination_reason: 'life',
        eliminated_by: 1,
        eliminated_at_seq: 9,
        eliminated_round: 1,
        elimination_cause: null,
      });
    }
    expect(seatOf(after, 4).eliminated_at_seq).toBe(6);
    expect(seatOf(after, 1).life).toBe(46);
    expect(inGame(after)).toEqual([1]);
    expect(after.no_winner).toBe(false);
    expect(after.winner_seat).toBe(1);
    expect(after.phase).toBe('ending');
  });

  it('criterion 4: amounts outside 1 to 999 and an eliminated source', () => {
    const state = activeGame(4);
    for (const amount of [0, -1, 1000, 5000]) {
      expect(codeOf(state, gd(1, amount, true))).toBe('invalid_amount');
    }
    for (const amount of [1, 999]) expect(codeOf(state, gd(1, amount, true))).toBe('ok');
    const out = run(state, concede(2));
    expect(codeOf(out, gd(2, 3, true))).toBe('seat_eliminated');
    expect(codeOf(out, gd(2, 0, true))).toBe('seat_eliminated');
  });

  it('criterion 5: the whole effect is one event; the fold without it is the state before', () => {
    const before = run(activeGame(4), monarch(3), initiative(2), lc(2, -38), lc(3, -38));
    const drained = run(before, gd(1, 3, true));
    expect(drained.last_seq).toBe(before.last_seq + 1);
    // life, the elimination fields, the hand-off and last_seq are the only changes...
    const changed = Object.keys(drained).filter(
      (k) => canonicalJson((drained as never)[k]) !== canonicalJson((before as never)[k]),
    );
    expect(changed.sort()).toEqual(['initiative', 'last_seq', 'monarch', 'seats']);
    // ...and the seats it eliminated carry its seq, nothing else refers to it.
    expect(drained.seats.filter((s) => s.eliminated_at_seq === drained.last_seq)).toHaveLength(2);
    // Folding the log without the event (6.5) leaves the state before it: the drain wrote nothing
    // that another event has to undo, so the later events apply to the same numbers.
    const log = [lc(1, -1), gd(1, 3, true), lc(4, -1)];
    expect(lives(run(activeGame(4), log[0]!, log[2]!))).toEqual([39, 40, 40, 39]);
    expect(lives(run(activeGame(4), ...log))).toEqual([48, 37, 37, 36]);
  });
});

describe('payload shape (4.8 check 1)', () => {
  const state = activeGame(4);
  it.each([
    ['gain absent', { source_seat: 1, amount: 3 }],
    ['gain null', { source_seat: 1, amount: 3, gain: null }],
    ['gain "true"', { source_seat: 1, amount: 3, gain: 'true' }],
    ['gain 1', { source_seat: 1, amount: 3, gain: 1 }],
    ['gain 0', { source_seat: 1, amount: 3, gain: 0 }],
    ['gain array', { source_seat: 1, amount: 3, gain: [true] }],
    ['amount "3"', { source_seat: 1, amount: '3', gain: true }],
    ['amount true', { source_seat: 1, amount: true, gain: true }],
    ['amount null', { source_seat: 1, amount: null, gain: true }],
    ['amount absent', { source_seat: 1, gain: true }],
    ['source absent', { amount: 3, gain: true }],
    ['source 0', { source_seat: 0, amount: 3, gain: true }],
    ['source 9', { source_seat: 9, amount: 3, gain: true }],
    ['source "1"', { source_seat: '1', amount: 3, gain: true }],
    ['source null', { source_seat: null, amount: 3, gain: true }],
    ['source 1.5', { source_seat: 1.5, amount: 3, gain: true }],
  ])('%s is invalid_payload', (_name, payload) => {
    expect(codeOf(state, make('group_drain', payload))).toBe('invalid_payload');
  });

  it('an empty payload is invalid_payload', () => {
    expect(codeOf(state, make('group_drain', {}))).toBe('invalid_payload');
  });

  it('unknown keys are ignored', () => {
    const e = make('group_drain', { source_seat: 1, amount: 3, gain: false, extra: { a: 1 } });
    expect(lives(run(state, e))).toEqual([40, 37, 37, 37]);
  });
});

describe('check order (4.8)', () => {
  it('shape, phase, unknown_seat, seat_eliminated, amount, in that order', () => {
    const seated = activeGame(4);
    expect(codeOf(seated, make('group_drain', { source_seat: 7, amount: 0 }))).toBe(
      'invalid_payload',
    );
    const notRunning = { ...seated, phase: 'finished' as const };
    expect(codeOf(notRunning, gd(7, 0, true))).toBe('invalid_phase');
    expect(codeOf(seated, gd(7, 0, true))).toBe('unknown_seat');
    expect(codeOf(run(seated, concede(2)), gd(2, 0, true))).toBe('seat_eliminated');
    expect(codeOf(seated, gd(1, 0, true))).toBe('invalid_amount');
  });

  it('the numbered codes of 4.8 are the ones tested here, in order', () => {
    const lines = contract.split('\n');
    const start = lines.findIndex((l) => l.startsWith('### 4.8 '));
    const end = lines.findIndex((l, i) => i > start && /^###? /.test(l));
    const codes: string[] = [];
    for (const l of lines.slice(start, end)) {
      if (!/^\d\. \*\*/.test(l)) continue;
      const code = [...l.matchAll(/`([a-z_]+)`/g)]
        .map((t) => t[1]!)
        .find((t) => (REDUCER_ERROR_CODES as readonly string[]).includes(t));
      if (code !== undefined) codes.push(code);
    }
    expect(codes).toEqual([
      'invalid_payload',
      'invalid_phase',
      'unknown_seat',
      'seat_eliminated',
      'invalid_amount',
      'invalid_amount',
    ]);
  });
});

describe('phases', () => {
  const base = activeGame(4);
  it.each(['lobby', 'finished'] as const)('%s is invalid_phase', (phase) => {
    expect(codeOf({ ...base, phase }, gd(1, 3, true))).toBe('invalid_phase');
  });
  it('abandoned is invalid_phase', () => {
    expect(codeOf({ ...base, phase: 'abandoned', resume_phase: 'active' }, gd(1, 3, true))).toBe(
      'invalid_phase',
    );
  });
  it('ending follows active', () => {
    const after = run({ ...base, phase: 'ending' }, gd(1, 3, true));
    expect(lives(after)).toEqual([49, 37, 37, 37]);
    expect(after.phase).toBe('ending');
  });
});

describe('who is drained and the total', () => {
  it('the total counts the eliminated seats and skips the ones already out', () => {
    const state = outAt(withSeat(activeGame(4), 2, { life: 1 }), 4, 5);
    const after = run(state, gd(1, 3, true));
    // seats 2 (1 -> -2, eliminated) and 3 (37) are drained: 2 x 3 = 6
    expect(lives(after)).toEqual([46, -2, 37, 40]);
    expect(inGame(after)).toEqual([1, 3]);
  });

  it('an eliminated opponent with a life that is not an integer is never read', () => {
    const state = outAt(withSeat(activeGame(4), 4, { life: 'x' as unknown as number }), 4, 5);
    expect(lives(run(state, gd(1, 3, true))).slice(0, 3)).toEqual([46, 37, 37]);
  });

  it('with no opponent left the event is valid and changes only last_seq', () => {
    let state = activeGame(4);
    state = outAt(outAt(outAt(state, 2, 5), 3, 5), 4, 5);
    for (const gain of [true, false]) {
      const after = run(state, gd(1, 3, gain));
      expect(canonicalJson(after)).toBe(canonicalJson({ ...state, last_seq: state.last_seq + 1 }));
    }
  });

  it('a seat already at 0 life and still in the game is drained and eliminated', () => {
    const state = withSeat(activeGame(3), 2, { life: 0 });
    const after = run(state, gd(1, 1, false));
    expect(seatOf(after, 2)).toMatchObject({
      life: -1,
      elimination_reason: 'life',
      eliminated_by: 1,
    });
  });

  it('the entries share one seq and round, and the source is never eliminated', () => {
    const state = { ...activeGame(8), round: 3 };
    const after = run(state, gd(5, 999, true));
    const seqs = new Set(after.seats.filter((s) => s.seat !== 5).map((s) => s.eliminated_at_seq));
    expect([...seqs]).toEqual([after.last_seq]);
    expect(after.seats.filter((s) => s.seat !== 5).every((s) => s.eliminated_round === 3)).toBe(
      true,
    );
    expect(seatOf(after, 5)).toMatchObject({ life: 40 + 7 * 999, eliminated_at_seq: null });
    expect(after.no_winner).toBe(false);
    expect(after.winner_seat).toBe(5);
  });

  it('commander damage, poison, counters and the turn are untouched', () => {
    const before = run(
      activeGame(4),
      make('commander_damage', { source_seat: 1, commander: 0, target_seat: 2, amount: 5 }),
      make('poison_changed', { seat: 3, delta: 4 }),
      make('counter_changed', { seat: 4, counter: 'energy', delta: 2 }),
    );
    const after = run(before, gd(1, 3, true));
    expect(after.commander_damage).toEqual(before.commander_damage);
    expect(after.seats.map((s) => [s.poison, s.energy, s.experience])).toEqual(
      before.seats.map((s) => [s.poison, s.energy, s.experience]),
    );
    expect([after.active_seat, after.turn, after.round]).toEqual([1, 1, 1]);
  });
});

describe('numbers in the state (4.8 check 6): all or nothing', () => {
  const MAX = 9007199254740991;
  const frozen = (state: GameState): GameState => deepFreeze(structuredClone(state));

  it('a drained seat whose life is not an integer rejects the whole event', () => {
    const state = frozen(withSeat(activeGame(4), 3, { life: '40' as unknown as number }));
    const r = apply(state, gd(1, 3, true));
    expect(r).toEqual({ ok: false, error: { code: 'invalid_amount' } });
  });

  it.each([true, 4.5, null, [], {}] as unknown[])('life %j is not an integer', (life) => {
    const state = withSeat(activeGame(4), 2, { life: life as number });
    expect(codeOf(state, gd(1, 1, false))).toBe('invalid_amount');
  });

  it('the source life is read only when gain is true', () => {
    const state = withSeat(activeGame(4), 1, { life: 'x' as unknown as number });
    expect(codeOf(state, gd(1, 3, true))).toBe('invalid_amount');
    expect(lives(run(state, gd(1, 3, false))).slice(1)).toEqual([37, 37, 37]);
  });

  it('with gain true and nobody to drain a source life that is not an integer is still invalid_amount', () => {
    let state = withSeat(activeGame(2), 1, { life: 'x' as unknown as number });
    state = outAt(state, 2, 5);
    expect(codeOf(state, gd(1, 3, true))).toBe('invalid_amount');
    expect(codeOf(state, gd(1, 3, false))).toBe('ok');
  });

  it('the gain may not leave the safe range, nor may the drain', () => {
    const top = { ...activeGame(4), seats: activeGame(4).seats.map((s) => ({ ...s, life: MAX })) };
    expect(codeOf(top, gd(1, 3, true))).toBe('invalid_amount');
    expect(lives(run(top, gd(1, 3, false)))).toEqual([MAX, MAX - 3, MAX - 3, MAX - 3]);
    // exactly at the bound: seat 1 at MAX - 9 gains 9 and reaches MAX
    const edge = withSeat(top, 1, { life: MAX - 9 });
    expect(seatOf(run(edge, gd(1, 3, true)), 1).life).toBe(MAX);
    expect(codeOf(withSeat(top, 1, { life: MAX - 8 }), gd(1, 3, true))).toBe('invalid_amount');
    const low = { ...top, seats: top.seats.map((s) => ({ ...s, life: -MAX })) };
    expect(codeOf(low, gd(1, 1, false))).toBe('invalid_amount');
    // one opponent at the bound and the rest fine: nobody is drained
    const one = withSeat(activeGame(4), 3, { life: -MAX });
    expect(codeOf(one, gd(1, 1, true))).toBe('invalid_amount');
  });

  it('a rejected event changes nothing and does not touch a frozen state', () => {
    const state = frozen(withSeat(activeGame(4), 4, { life: -MAX }));
    const before = canonicalJson(state);
    expect(apply(state, gd(1, 3, true)).ok).toBe(false);
    expect(canonicalJson(state)).toBe(before);
  });

  it('an accepted event does not mutate the state it was given', () => {
    const state = deepFreeze(structuredClone(activeGame(4)));
    const before = canonicalJson(state);
    expect(apply(state, gd(1, 3, true)).ok).toBe(true);
    expect(canonicalJson(state)).toBe(before);
  });
});

describe('the hand-off of the monarch and the initiative (4.8 rows 1 to 6)', () => {
  const crowns = (s: GameState): [number | null, number | null] => [s.monarch, s.initiative];
  /** A started 4-seat game with the given active seat (turns passed), monarch and initiative. */
  function table(active: number, m: number | null, i: number | null, ...low: number[]): GameState {
    let s = activeGame(4);
    for (let n = 1; n < active; n++) s = run(s, pass());
    if (m !== null) s = run(s, monarch(m));
    if (i !== null) s = run(s, initiative(i));
    return run(s, ...low.map((seat) => lc(seat, -38)));
  }

  it('row 1: the active source takes both', () => {
    expect(crowns(run(table(1, 3, 2, 2, 3), gd(1, 3, true)))).toEqual([1, 1]);
  });
  it('row 2: every opponent out, the active seat included: the only survivor takes both', () => {
    const after = run(table(1, 2, 3, 1, 2, 3), gd(4, 3, true));
    expect(crowns(after)).toEqual([4, 4]);
    expect(after.active_seat).toBe(1);
    expect(inGame(after)).toEqual([4]);
    expect(after.no_winner).toBe(false);
    expect(after.winner_seat).toBe(4);
    expect(after.phase).toBe('ending');
  });
  it('row 3: an active opponent that survives takes both', () => {
    expect(crowns(run(table(1, 2, 3, 2, 3), gd(4, 3, true)))).toEqual([1, 1]);
  });
  it('row 4: the active seat is out with the holders: the next survivor takes both', () => {
    expect(crowns(run(table(2, 2, 3, 2, 3), gd(1, 3, true)))).toEqual([4, 4]);
  });
  it('row 5: the scan skips the eliminated seats and wraps', () => {
    expect(crowns(run(table(3, 4, 3, 3, 4), gd(2, 3, true)))).toEqual([1, 1]);
  });
  it('row 6: nobody who holds a crown is out: no change', () => {
    expect(crowns(run(table(1, 1, 4, 2, 3), gd(1, 3, true)))).toEqual([1, 4]);
  });
  it('a crown never ends on an eliminated seat, and never becomes null while the source stands', () => {
    for (let m = 1; m <= 4; m++) {
      for (let i = 1; i <= 4; i++) {
        for (let active = 1; active <= 4; active++) {
          const after = run(table(active, m, i, 1, 2, 3, 4), gd(1, 3, true));
          expect(inGame(after)).toContain(1);
          for (const key of [after.monarch, after.initiative]) {
            expect(key).not.toBeNull();
            expect(inGame(after)).toContain(key);
          }
        }
      }
    }
  });
});

describe('a brute-force oracle written from the contract', () => {
  type Plain = { life: number; out: boolean };

  /** A small linear congruential generator: the cases are the same on every run. */
  function rng(seed: number): () => number {
    let x = seed;
    return () => {
      x = (x * 1103515245 + 12345) % 2147483648;
      return x / 2147483648;
    };
  }

  /** The next surviving seat after `active` in `order`, scanning `active` itself last, or null. */
  function nextSurvivor(order: number[], active: number | null, alive: Set<number>): number | null {
    const at = active === null ? -1 : order.indexOf(active);
    for (let step = 1; step <= order.length; step++) {
      const c = order[(at + step) % order.length]!;
      if (alive.has(c)) return c;
    }
    return null;
  }

  it('matches 1500 random tables', () => {
    const next = rng(617);
    const pick = (n: number): number => Math.floor(next() * n);
    for (let n = 0; n < 1500; n++) {
      const count = 2 + pick(7);
      let state = activeGame(count);
      // a random order (a seat_moved correction swaps two positions)
      for (let k = 0; k < pick(4); k++) {
        state = run(
          state,
          make('seat_moved', { from: 1 + pick(count), to: 1 + pick(count), correction: true }),
        );
      }
      const plain: Record<number, Plain> = {};
      for (const s of state.seats) plain[s.seat] = { life: 40, out: false };
      // random pre-eliminations (never the last seat) and low lives
      for (let id = 1; id <= count; id++) {
        const roll = next();
        const alive = Object.values(plain).filter((p) => !p.out).length;
        if (roll < 0.2 && alive > 1) {
          state = run(state, concede(id));
          plain[id]!.out = true;
        } else if (roll < 0.6) {
          const life = 1 + pick(12);
          state = run(state, lc(id, life - 40));
          plain[id]!.life = life;
        }
      }
      const alive = state.seats.filter((s) => s.eliminated_at_seq === null).map((s) => s.seat);
      const m = alive[pick(alive.length)]!;
      const i = alive[pick(alive.length)]!;
      state = run(state, monarch(m), initiative(i));
      const source = alive[pick(alive.length)]!;
      const amount = 1 + pick(15);
      const gain = next() < 0.5;
      const before = state;

      // the oracle, from 4.8
      const drained = alive.filter((id) => id !== source);
      const want: Record<number, number> = {};
      for (const id of before.seats.map((s) => s.seat)) want[id] = seatOf(before, id).life;
      for (const id of drained) want[id] = want[id]! - amount;
      if (gain) want[source] = want[source]! + amount * drained.length;
      const dead = drained.filter((id) => want[id]! <= 0);
      const survivors = new Set(alive.filter((id) => !dead.includes(id)));
      const holder = (h: number | null): number | null => {
        if (h === null || !dead.includes(h)) return h;
        if (before.active_seat !== null && survivors.has(before.active_seat))
          return before.active_seat;
        return nextSurvivor(before.order, before.active_seat, survivors);
      };

      const after = run(before, gd(source, amount, gain));
      for (const s of after.seats) {
        expect(s.life).toBe(want[s.seat]);
        const wasOut = seatOf(before, s.seat).eliminated_at_seq !== null;
        if (wasOut) expect(s).toEqual(seatOf(before, s.seat));
        else if (dead.includes(s.seat)) {
          expect([
            s.elimination_reason,
            s.eliminated_by,
            s.eliminated_at_seq,
            s.eliminated_round,
          ]).toEqual(['life', source, after.last_seq, 1]);
        } else expect(s.eliminated_at_seq).toBeNull();
      }
      expect([after.monarch, after.initiative]).toEqual([
        holder(before.monarch),
        holder(before.initiative),
      ]);
      expect(after.no_winner).toBe(false);
      const standing = after.seats.filter((s) => s.eliminated_at_seq === null);
      expect([after.phase, after.winner_seat]).toEqual(
        standing.length === 1 ? ['ending', standing[0]!.seat] : ['active', null],
      );
      expect(after.order).toEqual(before.order);
      expect(after.active_seat).toBe(before.active_seat);
    }
  });
});
