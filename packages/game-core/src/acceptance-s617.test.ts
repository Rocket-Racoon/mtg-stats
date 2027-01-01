import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { canonicalJson } from './canonical-json';
import { codeOf, joined, lobbyState, make, run, started } from './lobby.test.helpers';
import { apply, replay } from './reducer';
import { initialState } from './state';
import { REDUCER_ERROR_CODES } from './types';
import type { EventEnvelope, GameSettings, GameState, Phase, Seat } from './types';

/**
 * Acceptance tests of S-6.1.7 (group drain: each opponent loses N), written from the five
 * acceptance criteria of the story (issue #211), from the note S-6.1.3 left on the issue (shared
 * vectors for several seats eliminated by one event, and for earlier eliminations keeping their
 * own seq) and from CONTRACT.md 3, 4.1, 4.2, 4.4.10, 4.5.1, 4.5.2, 4.5.3, 4.7.6, 4.8, 6 and 8, not
 * from the handlers. The shared vectors are the primary proof for everything reachable through
 * events; this file adds the criteria with their own numbers, built through real events from
 * `game_created`, the check list and the example tables parsed from the contract (so the document
 * and the code cannot drift), the fold without the event (criterion 5), the phases and stored
 * numbers no log reaches, purity, and an oracle written from the contract's words over seeded
 * generated cases. The generator is Park-Miller, exact in both languages.
 *
 * Where the criteria and the contract differ in words (the contract wins, 4.1 and 4.8):
 * - Criterion 4 says an amount outside 1 to 999 is `invalid_amount`. That holds for every integer.
 *   A value that is not an integer at all (a fraction, a string, a boolean, `null`, absent, `NaN`,
 *   an integer beyond 2^53 - 1) is `invalid_payload`, as for the S-6.1.3 to S-6.1.5 handlers.
 * - Criterion 3 says that if only seat 1 is left, seat 1 is the provisional winner (S-6.7.1). The
 *   provisional winner is S-6.7.1's: 4.8 leaves `winner_seat`, `win_condition` and `phase` alone.
 *   What the reducer owes this story is that seat 1 is the only seat in the game, `no_winner` is
 *   `false` and `winner_seat` is `null`.
 *
 * The Python twin is `apps/api/app/games/tests/test_s617_acceptance.py`: same cases, same numbers.
 */

const contract = readFileSync(new URL('../CONTRACT.md', import.meta.url), 'utf8');
const MAX_SAFE = 9007199254740991;
const ABSENT = Symbol('absent');
/** A checksum of the labels and steps of the first 100 generated cases (the Python twin has the same). */
const CHECKSUM_OF_FIRST_100_CASES = 376810966;

type Payload = Record<string, unknown>;
interface PSeat {
  seat: number;
  life: unknown;
  poison: unknown;
  elimination_reason: string | null;
  eliminated_by: number | null;
  eliminated_at_seq: number | null;
  eliminated_round: number | null;
  elimination_cause: string | null;
  commanders: unknown[];
}
interface Plain {
  phase: string;
  round: number;
  turn: number;
  last_seq: number;
  no_winner: boolean;
  winner_seat: number | null;
  monarch: number | null;
  initiative: number | null;
  active_seat: number | null;
  first_seat: number | null;
  order: number[];
  seats: PSeat[];
  commander_damage: Record<string, Record<string, number>>;
  settings: Record<string, unknown>;
}

const ev = (type: string, payload: Payload = {}): EventEnvelope => make(type, payload);
/** `group_drain {source_seat, amount, gain}`; `ABSENT` leaves the key out. */
function gd(source: unknown, amount: unknown, gain: unknown = true): EventEnvelope {
  const payload: Payload = {};
  if (source !== ABSENT) payload.source_seat = source;
  if (amount !== ABSENT) payload.amount = amount;
  if (gain !== ABSENT) payload.gain = gain;
  return make('group_drain', payload);
}
const lc = (seat: number, delta: number, source?: number): EventEnvelope =>
  make(
    'life_changed',
    source === undefined ? { seat, delta } : { seat, delta, source_seat: source },
  );
const concede = (seat: number): EventEnvelope => make('player_conceded', { seat });
const declare = (seat: number, cause?: string): EventEnvelope =>
  make('player_eliminated', cause === undefined ? { seat } : { seat, cause });
const cd = (source: number, commander: number, target: number, amount: number): EventEnvelope =>
  make('commander_damage', { source_seat: source, commander, target_seat: target, amount });
const pc = (seat: number, delta: number, source?: number): EventEnvelope =>
  make(
    'poison_changed',
    source === undefined ? { seat, delta } : { seat, delta, source_seat: source },
  );
const turn = (): EventEnvelope => make('turn_passed');
const monarchSet = (seat: number): EventEnvelope => make('monarch_set', { seat });
const initiativeSet = (seat: number): EventEnvelope => make('initiative_set', { seat });
const MONARCH_KEYS = ['monarch', 'initiative'] as const;

interface Opts {
  count?: number;
  life?: number;
  first?: number;
}

/** The lobby of a game as a real log: `game_created` and the seats, no start. */
function lobbyLog(o: Opts = {}): EventEnvelope[] {
  const settings = {
    starting_life: o.life ?? 40,
    commander_damage_threshold: 21,
    poison_threshold: 10,
    trust_mode: 'casual',
  };
  return [
    ev('game_created', { settings }),
    ...Array.from({ length: o.count ?? 4 }, (_, i) => joined(i + 1)),
  ];
}
const lobbyOf = (o: Opts = {}): GameState => run(lobbyState(), ...lobbyLog(o));
/** A started game built from `game_created`, seat 1 first unless `first` says otherwise. */
const game = (o: Opts = {}): GameState => run(lobbyOf(o), started(o.first ?? 1));
/** The same game from the placeholder settings of `initialState` (they are not validated). */
const rawGame = (settings: Record<string, unknown>, count = 4): GameState =>
  run(
    lobbyState(settings as Partial<GameSettings>),
    ...Array.from({ length: count }, (_, i) => joined(i + 1)),
    started(1),
  );

const seatOf = (state: GameState, id: number): Seat => state.seats.find((s) => s.seat === id)!;
const lives = (state: GameState): unknown[] => state.seats.map((s) => s.life);
const inGame = (state: GameState): number[] =>
  state.seats.filter((s) => s.eliminated_at_seq === null).map((s) => s.seat);
const inPhase = (state: GameState, phase: Phase): GameState => ({
  ...state,
  phase,
  resume_phase: phase === 'abandoned' ? 'active' : null,
});
const withSeat = (state: GameState, id: number, changes: Record<string, unknown>): GameState => ({
  ...state,
  seats: state.seats.map((s) => (s.seat === id ? ({ ...s, ...changes } as Seat) : s)),
});
const canon = (state: GameState): string => canonicalJson(state);
const plain = (state: GameState): Plain => JSON.parse(canon(state)) as Plain;
/** Seat keys and top-level keys a group drain may change (4.8). */
const DRAIN_SEAT_KEYS = [
  'life',
  'elimination_reason',
  'eliminated_by',
  'eliminated_at_seq',
  'eliminated_round',
  'elimination_cause',
];
const DRAIN_TOP_KEYS = ['monarch', 'initiative', 'last_seq'];
/** The canonical state without the fields a group drain is allowed to change: "everything else". */
function everythingElse(state: GameState): string {
  const copy = JSON.parse(canon(state)) as Record<string, unknown> & { seats: PSeat[] };
  for (const s of copy.seats) for (const k of DRAIN_SEAT_KEYS) delete (s as never as Payload)[k];
  for (const k of DRAIN_TOP_KEYS) delete copy[k];
  return JSON.stringify(copy);
}
const eliminatedAt = (state: GameState, seq: number): number[] =>
  state.seats.filter((s) => s.eliminated_at_seq === seq).map((s) => s.seat);

/** Recursively freeze, so that any mutation by a reducer throws (modules are strict). */
function deepFreeze<T>(value: T): T {
  if (typeof value === 'object' && value !== null && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const v of Object.values(value)) deepFreeze(v);
  }
  return value;
}

/** Every kind of earlier elimination that exists, for a seat: [name, events, reason, by, cause]. */
type Killer = [string, (seat: number) => EventEnvelope[], string, number | null, string | null];
const KILLERS: Killer[] = [
  ['a concession', (s) => [concede(s)], 'concession', null, null],
  ['a host elimination', (s) => [declare(s, 'mill')], 'declared', null, 'mill'],
  ['life loss', (s) => [lc(s, -45, 1)], 'life', 1, null],
  ['commander damage', (s) => [cd(1, 0, s, 21)], 'commander_damage', 1, null],
  ['poison', (s) => [pc(s, 10, 1)], 'poison', 1, null],
];
const KILLER_ROWS = KILLERS.map(([name, kill, reason, by, cause]) => [
  name,
  kill,
  reason,
  by,
  cause,
]) as Array<[string, Killer[1], string, number | null, string | null]>;

// --- parsing the contract ---------------------------------------------------------------------

function section(headingPrefix: string): string {
  const lines = contract.split('\n');
  const start = lines.findIndex((l) => l.startsWith(headingPrefix));
  if (start < 0) throw new Error(`no section ${headingPrefix}`);
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i++) {
    if (/^#{1,4} /.test(lines[i]!)) {
      end = i;
      break;
    }
  }
  return lines.slice(start, end).join('\n');
}

/** The first reducer error code in each numbered item of a text, in order. */
function numberedCodes(text: string): string[] {
  const out: string[] = [];
  for (const m of text.matchAll(/^\d+\. (.*)$/gm)) {
    const code = [...m[1]!.matchAll(/`([a-z_]+)`/g)]
      .map((t) => t[1]!)
      .find((t) => (REDUCER_ERROR_CODES as readonly string[]).includes(t));
    if (code !== undefined) out.push(code);
  }
  return out;
}

/** Each table of `text`, as the rows whose first cell is a number, cells trimmed. */
function tables(text: string): string[][][] {
  const out: string[][][] = [];
  let current: string[][] | null = null;
  for (const line of text.split('\n')) {
    if (!line.startsWith('|')) {
      current = null;
      continue;
    }
    if (current === null) {
      current = [];
      out.push(current);
    }
    const cells = line
      .split('|')
      .slice(1, -1)
      .map((c) => c.trim());
    if (/^\d+$/.test(cells[0]!)) current.push(cells);
  }
  return out;
}
const numbersIn = (text: string): number[] => [...text.matchAll(/-?\d+/g)].map((m) => Number(m[0]));

const S48 = section('### 4.8 ');
const S48_TABLES = tables(S48);
const HAND_OFF_ROWS = S48_TABLES[0]!;
const EXAMPLE_ROWS = S48_TABLES[1]!;
const CHECKS_48 = numberedCodes(S48);

// ---------------------------------------------------------------------------------------------
describe('the contract text this file relies on', () => {
  it('4.8 lists six checks: shape, phase, unknown_seat, seat_eliminated, amount, numbers', () => {
    expect(CHECKS_48).toEqual([
      'invalid_payload',
      'invalid_phase',
      'unknown_seat',
      'seat_eliminated',
      'invalid_amount',
      'invalid_amount',
    ]);
  });

  it('the first four checks of 4.8 are the order of 4.5.1', () => {
    const shared = numberedCodes(section('#### 4.5.1 ')).slice(0, 4);
    expect(shared).toEqual(['invalid_payload', 'invalid_phase', 'unknown_seat', 'seat_eliminated']);
    expect(CHECKS_48.slice(0, 4)).toEqual(shared);
  });

  it('4.8 has two tables: the hand-off (6 rows) and the worked examples (16 rows)', () => {
    expect(S48_TABLES).toHaveLength(2);
    expect(HAND_OFF_ROWS.map((r) => Number(r[0]))).toEqual([1, 2, 3, 4, 5, 6]);
    expect(EXAMPLE_ROWS.map((r) => Number(r[0]))).toEqual(
      Array.from({ length: 16 }, (_, i) => i + 1),
    );
  });

  it('the registry row of group_drain gives the payload keys of the story', () => {
    const row = contract
      .split('\n')
      .find((l) => l.startsWith('| `group_drain`') && l.includes('S-6.1.7'))!;
    expect(row).toContain('`source_seat`, `amount`, `gain` (boolean)');
  });

  it('4.8 says only the reason life can fire and the full draw can never fire', () => {
    expect(S48).toContain('only the reason `life` can fire');
    expect(S48).toContain('a group drain never eliminates every seat that is still in the game');
  });

  it('4.8 and 4.1 give the amount range 1 to 999 and 3.2 the default 40', () => {
    expect(S48).toContain('is below 1 or above 999: `invalid_amount`');
    expect(
      section('### 3.2 ')
        .split('\n')
        .find((l) => l.startsWith('| `starting_life`'))!,
    ).toContain('| 1 to 999 ');
    expect(lobbyState().settings.starting_life).toBe(40);
  });

  it('4.5.2 step 4 and the routine entries are the ones 4.8 relies on: one call, ascending seats', () => {
    expect(S48).toContain('The handler makes **one call** to the routine');
    expect(S48).toContain('in **ascending seat id**');
  });

  it('every vector family the contract names for S-6.1.7 exists', () => {
    const names = [...contract.matchAll(/`((?:accept|reject)-group-drain-[a-z0-9-]+)(\*?)`/g)].map(
      (m) => ({ stem: m[1]!, prefix: m[2] === '*' }),
    );
    expect(names.length).toBeGreaterThanOrEqual(4);
    const dir = new URL('../vectors/', import.meta.url);
    const files = readdirSync(dir);
    for (const { stem, prefix } of names) {
      const found = prefix
        ? files.some((f) => f.startsWith(stem))
        : existsSync(new URL(`${stem}.json`, dir));
      expect(found, stem).toBe(true);
    }
  });
});

// ---------------------------------------------------------------------------------------------
describe('criterion 1: every opponent loses N and the source may gain the total', () => {
  it('a 4-seat game at 40, {source 1, amount 3, gain true}: seats 2, 3 and 4 at 37, seat 1 at 49', () => {
    const before = game();
    expect(lives(before)).toEqual([40, 40, 40, 40]);
    const after = run(before, gd(1, 3, true));
    expect(lives(after)).toEqual([49, 37, 37, 37]);
    expect(inGame(after)).toEqual([1, 2, 3, 4]);
    expect(after.last_seq).toBe(before.last_seq + 1);
  });

  it('the total is 9: 3 opponents times 3', () => {
    expect(seatOf(run(game(), gd(1, 3, true)), 1).life).toBe(40 + 3 * 3);
  });

  it('gain false: seats 2, 3 and 4 at 37 and seat 1 stays at 40', () => {
    expect(lives(run(game(), gd(1, 3, false)))).toEqual([40, 37, 37, 37]);
  });

  it('gain true and gain false on the same log differ only in the life of the source', () => {
    const base = game();
    const gained = run(base, gd(1, 3, true));
    const kept = run(base, gd(1, 3, false));
    expect(seatOf(gained, 1).life).toBe(49);
    expect(seatOf(kept, 1).life).toBe(40);
    expect(canon(withSeat(gained, 1, { life: 40 }))).toBe(canon(kept));
  });

  it.each([2, 3, 4])(
    'source seat %i (not the active seat 1): it gains 9, the others lose 3',
    (source) => {
      const after = run(game(), gd(source, 3, true));
      for (const seat of [1, 2, 3, 4]) {
        expect(seatOf(after, seat).life).toBe(seat === source ? 49 : 37);
      }
      expect(after.active_seat).toBe(1);
    },
  );

  it.each([2, 3, 4])('source seat %i with gain false keeps its 40', (source) => {
    const after = run(game(), gd(source, 3, false));
    for (const seat of [1, 2, 3, 4]) {
      expect(seatOf(after, seat).life).toBe(seat === source ? 40 : 37);
    }
  });

  it('a source that is not the active seat when another seat started: first seat 3, source 1', () => {
    const before = game({ first: 3 });
    expect(before.active_seat).toBe(3);
    expect(lives(run(before, gd(1, 3, true)))).toEqual([49, 37, 37, 37]);
  });

  it('amount 1 is the smallest drain: 39, 39, 39 and the source at 43', () => {
    expect(lives(run(game(), gd(1, 1, true)))).toEqual([43, 39, 39, 39]);
  });

  it('amount 999 takes every opponent to -959 and eliminates them together; the source gains 2997', () => {
    const before = game();
    const after = run(before, gd(1, 999, true));
    expect(lives(after)).toEqual([40 + 2997, -959, -959, -959]);
    expect(inGame(after)).toEqual([1]);
    expect(eliminatedAt(after, before.last_seq + 1)).toEqual([2, 3, 4]);
  });

  it('only the lives of the opponents and of the source change, and last_seq', () => {
    const before = run(game(), cd(1, 0, 2, 5), pc(2, 3), monarchSet(3), initiativeSet(4), turn());
    const after = run(before, gd(1, 3, true));
    expect(everythingElse(after)).toBe(everythingElse(before));
    expect([after.monarch, after.initiative]).toEqual([3, 4]);
    expect(after.commander_damage).toEqual(before.commander_damage);
    expect([after.active_seat, after.turn, after.round]).toEqual([2, 2, 1]);
    expect(after.no_winner).toBe(false);
    expect([after.winner_seat, after.win_condition, after.phase]).toEqual([null, null, 'active']);
  });

  it('the same numbers from the default settings of initialState, without a game_created', () => {
    expect(lives(run(rawGame({}), gd(1, 3, true)))).toEqual([49, 37, 37, 37]);
    expect(lives(run(rawGame({}), gd(1, 3, false)))).toEqual([40, 37, 37, 37]);
  });

  it('a different table: 5 seats at 30, {2, 4, true}: the source gains 16', () => {
    const after = run(game({ count: 5, life: 30 }), gd(2, 4, true));
    expect(lives(after)).toEqual([26, 46, 26, 26, 26]);
  });

  it('the seat count is read before the event: two group drains in a row compound', () => {
    expect(lives(run(game(), gd(1, 3, true), gd(1, 3, true)))).toEqual([58, 34, 34, 34]);
  });
});

// ---------------------------------------------------------------------------------------------
describe('criterion 2: an eliminated opponent is skipped', () => {
  describe.each(KILLER_ROWS)(
    'seat 4 eliminated earlier by %s',
    (_name, kill, reason, by, cause) => {
      const before = (): GameState => run(game(), ...kill(4));

      it('is a real elimination of the kind named', () => {
        const out = seatOf(before(), 4);
        expect([out.elimination_reason, out.eliminated_by, out.elimination_cause]).toEqual([
          reason,
          by,
          cause,
        ]);
        expect(out.eliminated_at_seq).toBe(game().last_seq + 1);
      });

      it('only seats 2 and 3 lose 3 and seat 1 gains 6', () => {
        const after = run(before(), gd(1, 3, true));
        expect([1, 2, 3].map((id) => seatOf(after, id).life)).toEqual([46, 37, 37]);
        expect(inGame(after)).toEqual([1, 2, 3]);
      });

      it('with gain false only seats 2 and 3 lose 3 and seat 1 stays at 40', () => {
        const after = run(before(), gd(1, 3, false));
        expect([1, 2, 3].map((id) => seatOf(after, id).life)).toEqual([40, 37, 37]);
      });

      it('seat 4 is untouched: every field, the elimination fields included', () => {
        const start = before();
        const after = run(start, gd(1, 3, true));
        expect(seatOf(after, 4)).toEqual(seatOf(start, 4));
      });

      it('nobody else is eliminated, the full draw does not fire and nothing else changes', () => {
        const start = before();
        const after = run(start, gd(1, 3, true));
        expect(after.no_winner).toBe(false);
        expect(everythingElse(after)).toBe(everythingElse(start));
        expect(after.last_seq).toBe(start.last_seq + 1);
      });
    },
  );

  it('two seats eliminated earlier (3 and 4): only seat 2 loses 3 and seat 1 gains 3', () => {
    const after = run(game(), concede(3), declare(4), gd(1, 3, true));
    expect([1, 2, 3, 4].map((id) => seatOf(after, id).life)).toEqual([43, 37, 40, 40]);
  });

  it('the seat eliminated is the middle one: seat 3 out, seats 2 and 4 lose 3', () => {
    const after = run(game(), concede(3), gd(1, 3, true));
    expect([1, 2, 3, 4].map((id) => seatOf(after, id).life)).toEqual([46, 37, 40, 37]);
  });
});

// ---------------------------------------------------------------------------------------------
describe('criterion 3: simultaneous eliminations share one seq', () => {
  /** Seats 2 and 3 brought to 2 life by life_changed events, as the criterion has it. */
  const atTwo = (o: Opts = {}): GameState => run(game(o), lc(2, -38), lc(3, -38));

  it('seats 2 and 3 are at 2 life and still in the game', () => {
    const before = atTwo();
    expect([2, 3].map((id) => seatOf(before, id).life)).toEqual([2, 2]);
    expect(inGame(before)).toEqual([1, 2, 3, 4]);
  });

  it('a drain of 3 eliminates both: life -1, reason life, eliminated_by 1, the seq of the event', () => {
    const before = atTwo();
    const after = run(before, gd(1, 3, true));
    const seq = before.last_seq + 1;
    for (const id of [2, 3]) {
      expect(seatOf(after, id)).toMatchObject({
        life: -1,
        elimination_reason: 'life',
        eliminated_by: 1,
        eliminated_at_seq: seq,
        eliminated_round: 1,
        elimination_cause: null,
      });
    }
    expect(after.last_seq).toBe(seq);
  });

  it('both share the same eliminated_at_seq, equal to the seq a server assigned to the event', () => {
    const before = atTwo();
    const seq = before.last_seq + 1;
    const after = run(
      before,
      make('group_drain', { source_seat: 1, amount: 3, gain: true }, { seq }),
    );
    expect(seatOf(after, 2).eliminated_at_seq).toBe(seq);
    expect(seatOf(after, 3).eliminated_at_seq).toBe(seq);
  });

  it('seat 4 survives at 37, seat 1 gains 9 to 49, nobody has won', () => {
    const after = run(atTwo(), gd(1, 3, true));
    expect(inGame(after)).toEqual([1, 4]);
    expect([1, 4].map((id) => seatOf(after, id).life)).toEqual([49, 37]);
    expect(after.no_winner).toBe(false);
    expect(after.winner_seat).toBeNull();
  });

  it('seat 4 was already eliminated: seat 1 is the only seat left, at 46 with gain', () => {
    const before = run(game(), concede(4), lc(2, -38), lc(3, -38));
    const after = run(before, gd(1, 3, true));
    expect(inGame(after)).toEqual([1]);
    expect(seatOf(after, 1).life).toBe(46);
    expect(seatOf(after, 4).eliminated_at_seq).toBe(before.last_seq - 2);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3]);
    expect(after.no_winner).toBe(false);
    expect(after.winner_seat).toBeNull();
  });

  // Criterion 3 says that if only seat 1 is left, seat 1 is the provisional winner (S-6.7.1). The
  // provisional winner is S-6.7.1's job (CONTRACT.md 4.8, 4.5.2): the reducer leaves winner_seat,
  // win_condition and phase alone, so this checks that seat 1 is the only seat in the game, that
  // nothing is a draw and that nothing the later story reads has been moved.
  it('a 3-seat game: both opponents eliminated at once leave seat 1 alone; nothing else moves', () => {
    const before = run(game({ count: 3 }), lc(2, -38), lc(3, -38));
    const after = run(before, gd(1, 3, true));
    expect(inGame(after)).toEqual([1]);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3]);
    expect(seatOf(after, 1)).toMatchObject({ life: 46, eliminated_at_seq: null });
    expect(after.no_winner).toBe(false);
    expect([after.winner_seat, after.win_condition, after.phase]).toEqual([null, null, 'active']);
    expect([after.active_seat, after.turn, after.round]).toEqual([1, 1, 1]);
  });

  it('every opponent of the 4-seat game at 2, 1 and 3 life is out at once, the source stands', () => {
    const before = run(game(), lc(2, -38), lc(3, -39), lc(4, -37));
    const after = run(before, gd(1, 3, true));
    expect([2, 3, 4].map((id) => seatOf(after, id).life)).toEqual([-1, -2, 0]);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3, 4]);
    for (const id of [2, 3, 4]) {
      expect(seatOf(after, id)).toMatchObject({ elimination_reason: 'life', eliminated_by: 1 });
    }
    expect(seatOf(after, 1)).toMatchObject({ life: 49, eliminated_at_seq: null });
    expect(after.no_winner).toBe(false);
    expect(after.winner_seat).toBeNull();
  });

  it('0 or less eliminates: 3 life at amount 3 is out, 4 life is not, 2 life is out', () => {
    const before = run(game(), lc(2, -37), lc(3, -36), lc(4, -38));
    const after = run(before, gd(1, 3, true));
    expect([2, 3, 4].map((id) => seatOf(after, id).life)).toEqual([0, 1, -1]);
    expect(inGame(after)).toEqual([1, 3]);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 4]);
  });

  it('eliminated_round is the round of the state when the drain was applied', () => {
    const roundTwo = run(game(), turn(), turn(), turn(), turn());
    expect(roundTwo.round).toBe(2);
    const before = run(roundTwo, lc(2, -38), lc(3, -38));
    const after = run(before, gd(1, 3, true));
    expect([2, 3].map((id) => seatOf(after, id).eliminated_round)).toEqual([2, 2]);
    expect(after.round).toBe(2);
  });

  it('the total counts the seats it eliminates: 3 each, 9 in all, even at -1', () => {
    const after = run(atTwo(), gd(1, 3, true));
    expect(seatOf(after, 1).life).toBe(40 + 9);
  });

  it('without gain the source keeps its life while the opponents are eliminated', () => {
    const after = run(atTwo(), gd(1, 3, false));
    expect(seatOf(after, 1).life).toBe(40);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3]);
  });

  it('the source is never eliminated by its own drain, even at 1 life, with or without gain', () => {
    for (const gain of [true, false]) {
      const before = run(game(), lc(1, -39));
      const after = run(before, gd(1, 3, gain));
      expect(seatOf(after, 1).eliminated_at_seq).toBeNull();
      expect(seatOf(after, 1).life).toBe(gain ? 10 : 1);
    }
  });

  it('a seat already at 0 life that is still in the game (unvalidated settings) is drained and out', () => {
    const after = run(rawGame({ starting_life: 0 }), gd(1, 1, true));
    expect(lives(after)).toEqual([3, -1, -1, -1]);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3, 4]);
  });
});

// ---------------------------------------------------------------------------------------------
describe('criterion 4: an amount outside 1 to 999 and an eliminated source are rejected', () => {
  it.each([0, -1, -3, -999, -1000, 1000, 1001, 5000])('amount %i is invalid_amount', (amount) => {
    expect(codeOf(game(), gd(1, amount))).toBe('invalid_amount');
  });

  it.each([1, 2, 998, 999])('amount %i is accepted', (amount) => {
    expect(codeOf(game(), gd(1, amount))).toBe('ok');
  });

  // Criterion 4 says "an amount outside 1 to 999 is invalid_amount". For a value that is not an
  // integer, 4.1 and 4.8 say invalid_payload: the amount cannot even be compared with the range.
  it.each([
    ['a fraction', 1.5],
    ['a string', '3'],
    ['true', true],
    ['false', false],
    ['null', null],
    ['an array', [3]],
    ['an object', {}],
    ['NaN', Number.NaN],
    ['an infinity', Number.POSITIVE_INFINITY],
    ['2^53', MAX_SAFE + 1],
    ['-2^53', -MAX_SAFE - 1],
    ['absent', ABSENT],
  ])('an amount that is %s is invalid_payload, not invalid_amount', (_name, amount) => {
    expect(codeOf(game(), gd(1, amount))).toBe('invalid_payload');
  });

  describe.each(KILLER_ROWS)('a source seat eliminated by %s', (_name, kill) => {
    it('is seat_eliminated, with or without gain and whatever the amount', () => {
      const state = run(game(), ...kill(4));
      for (const amount of [3, 1, 999, 0, 1000, -1]) {
        expect(codeOf(state, gd(4, amount, true)), `amount ${amount}`).toBe('seat_eliminated');
        expect(codeOf(state, gd(4, amount, false)), `amount ${amount}`).toBe('seat_eliminated');
      }
    });

    it('is rejected without a change, and the other seats can still drain', () => {
      const state = run(game(), ...kill(4));
      const snapshot = canon(state);
      expect(apply(state, gd(4, 3, true))).toEqual({
        ok: false,
        error: { code: 'seat_eliminated' },
      });
      expect(canon(state)).toBe(snapshot);
      expect(codeOf(state, gd(2, 3, true))).toBe('ok');
    });
  });

  it('a source seat eliminated by an earlier group drain is seat_eliminated', () => {
    const state = run(game(), lc(2, -38), gd(1, 3, true));
    expect(seatOf(state, 2).eliminated_by).toBe(1);
    expect(codeOf(state, gd(2, 3, true))).toBe('seat_eliminated');
  });

  it.each([5, 6, 7, 8])('source seat %i is not at a 4-seat table: unknown_seat', (source) => {
    expect(codeOf(game(), gd(source, 3))).toBe('unknown_seat');
  });

  it('seat 4 is unknown at a 3-seat table', () => {
    expect(codeOf(game({ count: 3 }), gd(4, 3))).toBe('unknown_seat');
  });

  it.each([
    ['0', 0],
    ['9', 9],
    ['-1', -1],
    ['255', 255],
    ['a string', '1'],
    ['null', null],
    ['a fraction', 1.5],
    ['true', true],
    ['absent', ABSENT],
  ])('a source seat that is %s can never be a seat: invalid_payload', (_name, source) => {
    expect(codeOf(game(), gd(source, 3))).toBe('invalid_payload');
  });

  describe('the order when several things are wrong at once', () => {
    const closed = (): GameState => inPhase(game(), 'finished');
    const unreadable = (): GameState => withSeat(game(), 3, { life: '40' });
    const cases: Array<[string, () => GameState, EventEnvelope, string]> = [
      [
        'a missing gain beats a lobby, an unknown source and a bad amount',
        lobbyOf,
        gd(7, 0, ABSENT),
        'invalid_payload',
      ],
      ['a lobby beats an unknown source and a bad amount', lobbyOf, gd(7, 0), 'invalid_phase'],
      ['a closed game beats an unknown source', closed, gd(7, 3), 'invalid_phase'],
      [
        'an unknown source beats a bad amount and an unreadable life',
        unreadable,
        gd(7, 0),
        'unknown_seat',
      ],
      [
        'an eliminated source beats a bad amount and an unreadable life',
        () => withSeat(run(unreadable(), concede(2)), 3, { life: '40' }),
        gd(2, 0),
        'seat_eliminated',
      ],
      [
        'a bad amount and an unreadable life are both invalid_amount',
        unreadable,
        gd(1, 0),
        'invalid_amount',
      ],
      ['an unreadable life alone is invalid_amount', unreadable, gd(1, 3), 'invalid_amount'],
    ];
    it.each(cases)('%s', (_name, build, event, code) => {
      expect(codeOf(build(), event)).toBe(code);
    });
  });

  it('every rejection changes nothing: the state keeps the same canonical bytes', () => {
    const state = run(game(), monarchSet(3), lc(2, -38));
    const snapshot = canon(state);
    for (const bad of [
      gd(1, 0),
      gd(1, 1000),
      gd(1, 3, ABSENT),
      gd(7, 3),
      gd(0, 3),
      gd(1, 1.5),
      gd(1, 3, 'true'),
    ]) {
      expect(apply(state, bad).ok).toBe(false);
      expect(canon(state)).toBe(snapshot);
    }
  });
});

// ---------------------------------------------------------------------------------------------
describe('criterion 5: a group drain is one event, so a revert is the fold without it', () => {
  // The revert itself is S-6.6.1's event and this file does not call or implement it. What the
  // criterion needs from the reducer is that the whole effect is one event with one seq, so that
  // the fold of the log without that event gives back every seat it touched. `replay` folds a log
  // as it is and applies no revert (6.5): the "without" logs below just omit the event.
  const prefix = (): EventEnvelope[] => [
    ...lobbyLog(),
    started(1),
    monarchSet(2),
    initiativeSet(3),
    lc(2, -38),
    lc(3, -38),
  ];
  const fold = (events: EventEnvelope[]): GameState => {
    const result = replay(lobbyState(), events);
    if (!result.ok) throw new Error(`replay stopped at ${result.index}: ${result.error.code}`);
    return result.state;
  };

  it('differs from the state before it only in the lives, the elimination fields, the crowns and last_seq', () => {
    const before = fold(prefix());
    const after = run(before, gd(1, 3, true));
    expect(everythingElse(after)).toBe(everythingElse(before));
    expect(after.no_winner).toBe(before.no_winner);
    expect(after.last_seq).toBe(before.last_seq + 1);
    // ... and these fields did change: lives, eliminations and both crowns.
    expect(lives(after)).toEqual([49, -1, -1, 37]);
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3]);
    expect([before.monarch, before.initiative]).toEqual([2, 3]);
    expect([after.monarch, after.initiative]).toEqual([1, 1]);
  });

  it('nothing but the eliminated_at_seq of the seats it eliminates refers to the drain', () => {
    const seq = fold(prefix()).last_seq + 1;
    const after = fold([...prefix(), gd(1, 3, true)]);
    const mentions = (JSON.stringify(after).match(new RegExp(`:${seq}(?![0-9])`, 'g')) ?? [])
      .length;
    // Two eliminated seats carry the seq as eliminated_at_seq, and last_seq is the third place.
    expect(mentions).toBe(3);
  });

  it('the log without the drain folds to the state before it: every seat, the crowns and the eliminations are restored together', () => {
    const before = fold(prefix());
    const after = fold([...prefix(), gd(1, 3, true)]);
    const without = fold(prefix());
    expect(canon(without)).toBe(canon(before));
    expect(canon(without)).not.toBe(canon(after));
    for (const id of [1, 2, 3, 4]) expect(seatOf(without, id)).toEqual(seatOf(before, id));
    expect(lives(without)).toEqual([40, 2, 2, 40]);
    expect(inGame(without)).toEqual([1, 2, 3, 4]);
    expect([without.monarch, without.initiative]).toEqual([2, 3]);
  });

  it('later events that follow the drain still fold without it (a life change on seat 4 and a turn)', () => {
    const later = [lc(4, -5), turn()];
    const withDrain = fold([...prefix(), gd(1, 3, true), ...later]);
    const without = fold([...prefix(), ...later]);
    expect(seatOf(withDrain, 4).life).toBe(32);
    expect(seatOf(without, 4).life).toBe(35);
    expect(inGame(without)).toEqual([1, 2, 3, 4]);
    expect(without.last_seq).toBe(withDrain.last_seq - 1);
    expect([without.active_seat, withDrain.active_seat]).toEqual([2, 4]);
  });

  it('replay with the drain rejects a later event that names a seat the drain eliminated; without it the event folds', () => {
    const later = lc(2, -1);
    const withDrain = replay(lobbyState(), [...prefix(), gd(1, 3, true), later]);
    expect(withDrain).toEqual({
      ok: false,
      index: prefix().length + 1,
      error: { code: 'seat_eliminated' },
    });
    const without = fold([...prefix(), later]);
    expect(seatOf(without, 2)).toMatchObject({ life: 1, eliminated_at_seq: null });
  });

  it('replay without the drain rejects a later event that only the drain made valid; no event is voided', () => {
    // Every seat starts 5 below the top of the safe range. Raising an opponent by 999 overflows
    // unless the drain of 999 took it down first.
    const settings = { starting_life: MAX_SAFE - 5 } as Partial<GameSettings>;
    const head = [...Array.from({ length: 4 }, (_, i) => joined(i + 1)), started(1)];
    const later = lc(2, 999);
    const log = [...head, gd(1, 999, false), later];
    const withDrain = replay(lobbyState(settings), log);
    expect(withDrain.ok).toBe(true);
    if (withDrain.ok) {
      expect(seatOf(withDrain.state, 2).life).toBe(MAX_SAFE - 5);
      expect(withDrain.state.voided).toEqual([]);
    }
    const without = replay(lobbyState(settings), [...head, later]);
    expect(without).toEqual({ ok: false, index: head.length, error: { code: 'invalid_amount' } });
  });

  it('a drain that eliminated several seats and moved both crowns is undone together', () => {
    const before = fold(prefix());
    const after = run(before, gd(1, 3, true));
    expect(inGame(after)).toEqual([1, 4]);
    const restored = fold(prefix());
    expect(inGame(restored)).toEqual([1, 2, 3, 4]);
    expect(restored.seats.every((s) => s.elimination_reason === null)).toBe(true);
    expect([restored.monarch, restored.initiative]).toEqual([2, 3]);
  });

  it('a drain that eliminated nobody leaves no trace but the lives and last_seq', () => {
    const before = game();
    const after = run(before, gd(1, 3, true));
    expect(everythingElse(after)).toBe(everythingElse(before));
    expect(after.seats.every((s) => s.eliminated_at_seq === null)).toBe(true);
    expect(canon(fold([...lobbyLog(), started(1)]))).toBe(canon(before));
  });
});

// ---------------------------------------------------------------------------------------------
describe('the multi-seat cases S-6.1.3 owed: several seats eliminated by one event', () => {
  it('several seats eliminated by one drain share eliminated_at_seq, the round and eliminated_by', () => {
    const before = run(game(), lc(2, -38), lc(3, -39), lc(4, -37));
    const after = run(before, gd(1, 3, true));
    const rows = [2, 3, 4].map((id) => seatOf(after, id));
    expect(new Set(rows.map((s) => s.eliminated_at_seq))).toEqual(new Set([after.last_seq]));
    expect(new Set(rows.map((s) => s.eliminated_round))).toEqual(new Set([1]));
    expect(new Set(rows.map((s) => s.eliminated_by))).toEqual(new Set([1]));
  });

  it('a seat eliminated earlier keeps its own seq and round while a later drain eliminates more', () => {
    const roundOne = run(game(), concede(2));
    const concededAt = roundOne.last_seq;
    // Play on to round 2: seat 2 is skipped, and the round goes up when play returns to seat 1.
    const roundTwo = run(roundOne, turn(), turn(), turn(), lc(3, -38), lc(4, -38));
    expect(roundTwo.round).toBe(2);
    const after = run(roundTwo, gd(1, 3, true));
    expect(seatOf(after, 2)).toMatchObject({
      eliminated_at_seq: concededAt,
      eliminated_round: 1,
      elimination_reason: 'concession',
      eliminated_by: null,
    });
    for (const id of [3, 4]) {
      expect(seatOf(after, id)).toMatchObject({
        eliminated_at_seq: after.last_seq,
        eliminated_round: 2,
        elimination_reason: 'life',
        eliminated_by: 1,
      });
    }
    expect(seatOf(after, 2).life).toBe(40);
    expect(seatOf(after, 1).life).toBe(40 + 6);
  });

  it('seats eliminated by an earlier drain keep that seq and are skipped by the next drain', () => {
    const first = run(game(), lc(2, -38), gd(1, 3, false));
    const firstSeq = first.last_seq;
    const after = run(first, gd(1, 5, true));
    expect(seatOf(after, 2)).toEqual(seatOf(first, 2));
    expect(seatOf(after, 2).eliminated_at_seq).toBe(firstSeq);
    expect(lives(after)).toEqual([40 + 10, -1, 32, 32]);
  });

  it('after every opponent is out the source is the only seat: nobody else can drain, the source drains nobody', () => {
    const before = run(game(), lc(2, -38), lc(3, -38), lc(4, -38));
    const after = run(before, gd(1, 3, true));
    expect(inGame(after)).toEqual([1]);
    for (const other of [2, 3, 4]) expect(codeOf(after, gd(other, 3))).toBe('seat_eliminated');
    const again = run(after, gd(1, 3, true));
    expect(again.last_seq).toBe(after.last_seq + 1);
    expect(canon({ ...again, last_seq: after.last_seq })).toBe(canon(after));
    expect(seatOf(again, 1).life).toBe(49);
  });

  it('the last seat conceding afterwards follows the existing full-draw rule', () => {
    const before = run(game(), lc(2, -38), lc(3, -38), lc(4, -38));
    const drained = run(before, gd(1, 3, true));
    expect(drained.no_winner).toBe(false);
    const after = run(drained, concede(1));
    expect(after.no_winner).toBe(true);
    expect(seatOf(after, 1)).toMatchObject({
      elimination_reason: 'concession',
      eliminated_by: null,
      eliminated_at_seq: after.last_seq,
    });
    for (const id of [2, 3, 4]) {
      expect(seatOf(after, id).eliminated_at_seq).toBe(drained.last_seq);
    }
    expect(after.winner_seat).toBeNull();
  });

  it('the last seat losing its life afterwards is a full draw too, and the crowns become null', () => {
    const before = run(game(), monarchSet(2), initiativeSet(1), lc(2, -38), lc(3, -38), lc(4, -38));
    const drained = run(before, gd(1, 3, true));
    expect([drained.monarch, drained.initiative]).toEqual([1, 1]);
    const after = run(drained, lc(1, -49, 1));
    expect(after.no_winner).toBe(true);
    expect(seatOf(after, 1)).toMatchObject({ elimination_reason: 'life', eliminated_by: 1 });
    expect([after.monarch, after.initiative]).toEqual([null, null]);
  });
});

// ---------------------------------------------------------------------------------------------
describe('turn_passed after a drain: the walk skips the eliminated seats and the round rule holds', () => {
  /** Hand-derived from 4.4.10: `[turn, round, active]` after each pass. */
  const afterPasses = (state: GameState, n: number): Array<[number, number, number | null]> => {
    const trace: Array<[number, number, number | null]> = [];
    let current = state;
    for (let i = 0; i < n; i++) {
      current = run(current, turn());
      trace.push([current.turn, current.round, current.active_seat]);
    }
    return trace;
  };

  it('the active seat 2 is eliminated with seat 3: the next pass goes to seat 4 and the round stays', () => {
    const before = run(game(), turn(), lc(2, -38), lc(3, -38));
    expect([before.active_seat, before.turn, before.round]).toEqual([2, 2, 1]);
    const drained = run(before, gd(1, 3, true));
    expect(seatOf(drained, 2).eliminated_at_seq).not.toBeNull();
    expect([drained.active_seat, drained.turn, drained.round]).toEqual([2, 2, 1]);
    // 2 -> 4 (walks 3, 4; seat 1 is not walked), 4 -> 1 (round 2), 1 -> 4 (walks 2, 3, 4), 4 -> 1.
    expect(afterPasses(drained, 4)).toEqual([
      [3, 1, 4],
      [4, 2, 1],
      [5, 2, 4],
      [6, 3, 1],
    ]);
  });

  it('seat 2 drains the first seat (active) and seat 3: the round goes up only when play passes the first seats place', () => {
    const before = run(game(), lc(1, -38), lc(3, -38));
    const drained = run(before, gd(2, 3, true));
    expect(eliminatedAt(drained, drained.last_seq)).toEqual([1, 3]);
    expect(drained.active_seat).toBe(1);
    // 1 (out) -> 2 (row 11: no round), 2 -> 4 (walks 3, 4), 4 -> 2 (walks 1, 2: round 2).
    expect(afterPasses(drained, 3)).toEqual([
      [2, 1, 2],
      [3, 1, 4],
      [4, 2, 2],
    ]);
  });

  it('every opponent eliminated: the one seat left takes every turn and every pass is a new round (row 15)', () => {
    const before = run(game(), lc(2, -38), lc(3, -38), lc(4, -38));
    const drained = run(before, gd(1, 3, true));
    expect(afterPasses(drained, 2)).toEqual([
      [2, 2, 1],
      [3, 3, 1],
    ]);
  });

  it('the active seat is an opponent eliminated with the others: the source, alone, is next (walks 3, 4)', () => {
    const before = run(game(), turn(), lc(1, -38), lc(2, -38), lc(3, -38));
    const drained = run(before, gd(4, 3, true));
    expect(inGame(drained)).toEqual([4]);
    expect(drained.active_seat).toBe(2);
    // 2 -> 4 walks 3, 4 (seat 1 is not walked); 4 -> 4 walks every position, so the round goes up.
    expect(afterPasses(drained, 2)).toEqual([
      [3, 1, 4],
      [4, 2, 4],
    ]);
  });

  it('first seat 3 and order [1,2,3,4]: seats 4 and 1 drained out, the walk and the rounds follow the contract', () => {
    const before = run(game({ first: 3 }), lc(4, -38), lc(1, -38));
    const drained = run(before, gd(2, 3, true));
    expect(eliminatedAt(drained, drained.last_seq)).toEqual([1, 4]);
    // Active 3. 3 -> 2 (walks 4, 1, 2: the first seat 3 is not walked); 2 -> 3 (walks 3: round 2).
    expect(afterPasses(drained, 2)).toEqual([
      [2, 1, 2],
      [3, 2, 3],
    ]);
  });
});

// ---------------------------------------------------------------------------------------------
describe('check order (4.8): every set of simultaneous violations gives the earliest check', () => {
  type Ctx = [GameState, Payload];
  type Maker = (ctx: Ctx) => Ctx;
  const base = (): Ctx => [game(), { source_seat: 1, amount: 3, gain: true }];
  const outFrom = (state: GameState, id: number): GameState =>
    withSeat(state, id, {
      elimination_reason: 'concession',
      eliminated_at_seq: 1,
      eliminated_round: 1,
    });
  // One maker per numbered check of 4.8, in the order of the list.
  const MAKERS: Maker[] = [
    ([s, p]) => [s, Object.fromEntries(Object.entries(p).filter(([k]) => k !== 'gain'))],
    ([s, p]) => [inPhase(s, 'finished'), p],
    ([s, p]) => [s, { ...p, source_seat: 7 }],
    ([s, p]) => [outFrom(s, 2), { ...p, source_seat: 2 }],
    ([s, p]) => [s, { ...p, amount: 0 }],
    ([s, p]) => [withSeat(s, 3, { life: '40' }), p],
  ];
  const ev8 = (p: Payload): EventEnvelope => make('group_drain', p);

  it('the listed codes and the makers agree in number', () => {
    expect(MAKERS).toHaveLength(CHECKS_48.length);
  });

  it('with no violation the event is accepted, and each violation alone gives its own code', () => {
    const [s0, p0] = base();
    expect(codeOf(s0, ev8(p0))).toBe('ok');
    MAKERS.forEach((maker, i) => {
      const [s, p] = maker(base());
      expect(codeOf(s, ev8(p)), `check ${i + 1}`).toBe(CHECKS_48[i]);
    });
  });

  it('every one of the 63 non-empty sets of violations gives the code of the earliest check in it', () => {
    const failures: string[] = [];
    for (let mask = 1; mask < 1 << MAKERS.length; mask++) {
      const picked = MAKERS.map((_, i) => i).filter((i) => (mask & (1 << i)) !== 0);
      let ctx = base();
      // The latest check is applied first, so an earlier violation of the same field wins.
      for (const i of [...picked].reverse()) ctx = MAKERS[i]!(ctx);
      const actual = codeOf(ctx[0], ev8(ctx[1]));
      const wanted = CHECKS_48[picked[0]!];
      if (actual !== wanted) failures.push(`${picked.map((i) => i + 1).join('+')} gave ${actual}`);
    }
    expect(failures).toEqual([]);
  });
});

// ---------------------------------------------------------------------------------------------
describe('the worked examples of 4.8, row by row (parsed so the tables and the code cannot drift)', () => {
  /** The scenario of a hand-off row: 4 seats, `order` [1,2,3,4], source and active seat as given. */
  function handOffState(row: string[]): { state: GameState; source: number; out: number[] } {
    const [source, active] = numbersIn(row[1]!) as [number, number];
    const out = numbersIn(row[2]!);
    const [monarch, initiative] = numbersIn(row[3]!) as [number, number];
    let state = game();
    for (let i = 1; i < active; i++) state = run(state, turn());
    state = run(state, monarchSet(monarch), initiativeSet(initiative));
    for (const id of out) state = run(state, lc(id, -38));
    expect(state.active_seat).toBe(active);
    return { state, source, out };
  }

  it.each([1, 2, 3, 4, 5, 6])('hand-off row %i', (n) => {
    const row = HAND_OFF_ROWS[n - 1]!;
    const { state, source, out } = handOffState(row);
    const after = run(state, gd(source, 3, true));
    expect(eliminatedAt(after, after.last_seq)).toEqual(out);
    expect([after.monarch, after.initiative]).toEqual(numbersIn(row[4]!));
    expect(after.no_winner).toBe(false);
    // The source stands, so neither crown is ever null and neither ends on an eliminated seat.
    for (const key of MONARCH_KEYS) {
      expect(seatOf(after, after[key]!).eliminated_at_seq).toBeNull();
    }
  });

  interface Spec {
    /** Numbers the result cell must mention. */
    mentions?: number[];
    /** The code the result cell must name; every event of `bad` must give it. */
    code?: string;
    bad?: Array<[GameState, EventEnvelope]>;
    check?: () => void;
  }
  const CODE_IN_CELL = /`(invalid_[a-z]+|seat_eliminated|unknown_[a-z]+)`/;
  const out = (state: GameState, id: number) =>
    expect(seatOf(state, id)).toMatchObject({ elimination_reason: 'life', eliminated_by: 1 });
  const staysIn = (state: GameState, id: number) =>
    expect(seatOf(state, id).eliminated_at_seq).toBeNull();

  const SPECS: Record<number, Spec> = {
    1: {
      mentions: [37, 49, 9],
      check: () => {
        const s = run(game(), gd(1, 3, true));
        expect(lives(s)).toEqual([49, 37, 37, 37]);
        expect(inGame(s)).toEqual([1, 2, 3, 4]);
      },
    },
    2: {
      mentions: [37, 40],
      check: () => expect(lives(run(game(), gd(1, 3, false)))).toEqual([40, 37, 37, 37]),
    },
    3: {
      mentions: [37, 46, 6, 40],
      check: () => {
        const s = run(game(), concede(4), gd(1, 3, true));
        expect(lives(s)).toEqual([46, 37, 37, 40]);
        expect(seatOf(s, 4).elimination_reason).toBe('concession');
      },
    },
    4: {
      mentions: [-1, 46],
      check: () => {
        const before = run(game(), concede(4), lc(2, -38), lc(3, -38));
        const s = run(before, gd(1, 3, true));
        expect(lives(s)).toEqual([46, -1, -1, 40]);
        out(s, 2);
        out(s, 3);
        expect(eliminatedAt(s, s.last_seq)).toEqual([2, 3]);
        expect(seatOf(s, 4).eliminated_at_seq).toBe(before.last_seq - 2);
        expect([s.no_winner, s.winner_seat]).toEqual([false, null]);
      },
    },
    5: {
      mentions: [37, 49],
      check: () => {
        const s = run(game(), lc(2, -38), lc(3, -38), gd(1, 3, true));
        expect(lives(s)).toEqual([49, -1, -1, 37]);
        expect(eliminatedAt(s, s.last_seq)).toEqual([2, 3]);
        staysIn(s, 4);
      },
    },
    6: {
      mentions: [-1, -2, 0, 49],
      check: () => {
        const s = run(game(), lc(2, -38), lc(3, -39), lc(4, -37), gd(1, 3, true));
        expect(lives(s)).toEqual([49, -1, -2, 0]);
        expect(eliminatedAt(s, s.last_seq)).toEqual([2, 3, 4]);
        expect([s.no_winner, s.winner_seat, s.phase]).toEqual([false, null, 'active']);
      },
    },
    7: {
      check: () => {
        const before = run(game(), concede(2), concede(3), concede(4));
        const s = run(before, gd(1, 3, true));
        expect(canon({ ...s, last_seq: before.last_seq })).toBe(canon(before));
        expect(s.last_seq).toBe(before.last_seq + 1);
      },
    },
    8: {
      mentions: [-959, 3037],
      check: () => {
        const s = run(game(), gd(1, 999, true));
        expect(lives(s)).toEqual([3037, -959, -959, -959]);
        expect(eliminatedAt(s, s.last_seq)).toEqual([2, 3, 4]);
      },
    },
    9: {
      code: 'invalid_amount',
      bad: [0, -3, 1000].map((a): [GameState, EventEnvelope] => [game(), gd(1, a, true)]),
    },
    10: {
      code: 'seat_eliminated',
      bad: [
        [run(game(), concede(2)), gd(2, 3, true)],
        [run(game(), concede(2)), gd(2, 0, false)],
      ],
    },
    11: {
      code: 'invalid_payload',
      bad: [ABSENT, null, 'true', 1].map((g): [GameState, EventEnvelope] => [game(), gd(1, 3, g)]),
    },
    12: {
      code: 'unknown_seat',
      bad: [3, 0].map((a): [GameState, EventEnvelope] => [game(), gd(5, a, true)]),
    },
    13: {
      code: 'invalid_amount',
      bad: [[rawGame({ starting_life: '40' }), gd(1, 3, true)]],
    },
    14: {
      mentions: [9007199254740988],
      code: 'invalid_amount',
      bad: [[rawGame({ starting_life: MAX_SAFE }), gd(1, 3, true)]],
      check: () => {
        const s = run(rawGame({ starting_life: MAX_SAFE }), gd(1, 3, false));
        expect(lives(s)).toEqual([MAX_SAFE, MAX_SAFE - 3, MAX_SAFE - 3, MAX_SAFE - 3]);
      },
    },
    15: {
      mentions: [-1, 3],
      check: () => {
        const s = run(rawGame({ starting_life: 0 }), gd(1, 1, true));
        expect(lives(s)).toEqual([3, -1, -1, -1]);
        for (const id of [2, 3, 4]) out(s, id);
        staysIn(s, 1);
      },
    },
    16: { code: 'invalid_phase', bad: [[lobbyOf(), gd(1, 3, true)]] },
  };

  it('has a spec for each of the sixteen rows', () => {
    expect(Object.keys(SPECS).map(Number)).toEqual(Array.from({ length: 16 }, (_, i) => i + 1));
  });

  it.each(Array.from({ length: 16 }, (_, i) => [i + 1] as const))('row %i', (n) => {
    const spec = SPECS[n]!;
    const result = EXAMPLE_ROWS[n - 1]![3]!;
    for (const m of spec.mentions ?? []) {
      expect(result, `row ${n} mentions ${m}`).toMatch(new RegExp(`(^|[^0-9])-?${m}([^0-9]|$)`));
    }
    if (spec.code !== undefined) {
      expect(result).toContain(`\`${spec.code}\``);
      for (const [state, e] of spec.bad!) expect(codeOf(state, e)).toBe(spec.code);
    } else {
      expect(result).not.toMatch(CODE_IN_CELL);
    }
    spec.check?.();
  });
});

// ---------------------------------------------------------------------------------------------
describe('phases: lobby, finished and abandoned reject; active and ending accept', () => {
  it('the lobby is invalid_phase and nothing changes', () => {
    const lobby = lobbyOf();
    const snapshot = canon(lobby);
    expect(apply(lobby, gd(1, 3, true))).toEqual({ ok: false, error: { code: 'invalid_phase' } });
    expect(canon(lobby)).toBe(snapshot);
    expect(lives(lobby)).toEqual([40, 40, 40, 40]);
  });

  it.each(['finished', 'abandoned'] as const)('%s is invalid_phase', (phase) => {
    expect(codeOf(inPhase(game(), phase), gd(1, 3, true))).toBe('invalid_phase');
  });

  it('active is accepted', () => {
    expect(codeOf(game(), gd(1, 3, true))).toBe('ok');
  });

  it('ending (hand-built) is accepted, stays in ending and has the effect it has in active', () => {
    const inActive = run(game(), gd(1, 3, true));
    const inEnding = run(inPhase(game(), 'ending'), gd(1, 3, true));
    expect(inEnding.phase).toBe('ending');
    expect(canon(inEnding)).toBe(canon({ ...inActive, phase: 'ending' }));
  });

  it('ending: eliminations and the crown hand-off work as in active', () => {
    const start = inPhase(
      run(game(), monarchSet(3), initiativeSet(2), lc(2, -38), lc(3, -38)),
      'ending',
    );
    const after = run(start, gd(1, 3, true));
    expect(eliminatedAt(after, after.last_seq)).toEqual([2, 3]);
    expect([after.monarch, after.initiative, after.phase]).toEqual([1, 1, 'ending']);
  });

  it('ending: the other rules hold', () => {
    const ending = inPhase(game(), 'ending');
    expect(codeOf(ending, gd(7, 3))).toBe('unknown_seat');
    expect(codeOf(ending, gd(1, 0))).toBe('invalid_amount');
    expect(codeOf(ending, gd(1, 3, ABSENT))).toBe('invalid_payload');
    expect(codeOf(run(ending, concede(2)), gd(2, 3))).toBe('seat_eliminated');
  });

  it('a closed game takes no drain and so no hand-off', () => {
    const state = inPhase(run(game(), monarchSet(3), lc(3, -38)), 'finished');
    expect(codeOf(state, gd(1, 3, true))).toBe('invalid_phase');
    expect(state.monarch).toBe(3);
  });
});

// ---------------------------------------------------------------------------------------------
describe('stored numbers (4.8 check 6) and all or nothing', () => {
  const UNREADABLE: Array<[string, unknown]> = [
    ['a string', '40'],
    ['null', null],
    ['true', true],
    ['a fraction', 40.5],
    ['2^53', MAX_SAFE + 1],
    ['an array', [40]],
  ];

  describe.each([2, 3, 4])('the life of drained seat %i', (id) => {
    it.each(UNREADABLE)('is %s: invalid_amount and no seat changes', (_name, life) => {
      const state = withSeat(game(), id, { life });
      const snapshot = JSON.stringify(state);
      for (const gain of [true, false]) {
        expect(apply(state, gd(1, 3, gain))).toEqual({
          ok: false,
          error: { code: 'invalid_amount' },
        });
      }
      expect(JSON.stringify(state)).toBe(snapshot);
    });
  });

  it('a rejection changes nothing even when the other opponents would have been eliminated', () => {
    const state = withSeat(run(game(), lc(2, -38), lc(3, -38)), 4, { life: '40' });
    const snapshot = canon(state);
    expect(codeOf(state, gd(1, 3, true))).toBe('invalid_amount');
    expect(canon(state)).toBe(snapshot);
    expect(lives(state)).toEqual([40, 2, 2, '40']);
  });

  it('the life of an eliminated opponent is never read, whatever it holds', () => {
    for (const [, life] of UNREADABLE) {
      const state = withSeat(run(game(), concede(4)), 4, { life });
      const after = run(state, gd(1, 3, true));
      expect(seatOf(after, 4).life).toEqual(life);
      expect(seatOf(after, 1).life).toBe(46);
    }
  });

  it('the life of the source is read only when gain is true', () => {
    for (const [, life] of UNREADABLE) {
      const state = withSeat(game(), 1, { life });
      expect(codeOf(state, gd(1, 3, true))).toBe('invalid_amount');
      const kept = run(state, gd(1, 3, false));
      expect(seatOf(kept, 1).life).toEqual(life);
      expect(lives(kept).slice(1)).toEqual([37, 37, 37]);
    }
  });

  it('with gain true and nobody to drain, an unreadable source life is still invalid_amount', () => {
    const alone = withSeat(run(game(), concede(2), concede(3), concede(4)), 1, { life: '40' });
    expect(codeOf(alone, gd(1, 3, true))).toBe('invalid_amount');
    expect(codeOf(alone, gd(1, 3, false))).toBe('ok');
  });

  it('the gain may end exactly at 2^53 - 1 and not one above', () => {
    expect(seatOf(run(withSeat(game(), 1, { life: MAX_SAFE - 9 }), gd(1, 3, true)), 1).life).toBe(
      MAX_SAFE,
    );
    expect(codeOf(withSeat(game(), 1, { life: MAX_SAFE - 8 }), gd(1, 3, true))).toBe(
      'invalid_amount',
    );
  });

  it('an opponent may end exactly at -(2^53 - 1) and not one below', () => {
    const edge = withSeat(game(), 2, { life: -MAX_SAFE + 3 });
    const after = run(edge, gd(1, 3, false));
    expect(seatOf(after, 2)).toMatchObject({ life: -MAX_SAFE, elimination_reason: 'life' });
    expect(codeOf(withSeat(game(), 2, { life: -MAX_SAFE + 2 }), gd(1, 3, false))).toBe(
      'invalid_amount',
    );
  });

  it('the gain total is read from the drained seats only: skipped seats do not raise it past the limit', () => {
    const state = withSeat(run(game(), concede(3), concede(4)), 1, { life: MAX_SAFE - 3 });
    expect(seatOf(run(state, gd(1, 3, true)), 1).life).toBe(MAX_SAFE);
    expect(codeOf(withSeat(game(), 1, { life: MAX_SAFE - 3 }), gd(1, 3, true))).toBe(
      'invalid_amount',
    );
  });
});

// ---------------------------------------------------------------------------------------------
describe('purity: neither the input state nor the event is mutated', () => {
  const holding = (): GameState =>
    run(game(), monarchSet(3), initiativeSet(2), lc(2, -38), lc(3, -38));
  const closing = (): GameState => run(holding(), concede(4));
  const EVENTS: EventEnvelope[] = [
    gd(1, 3, true),
    gd(1, 3, false),
    gd(4, 3, true),
    gd(2, 3, true),
    gd(1, 999, true),
    gd(1, 0, true),
    gd(7, 3, true),
    gd(1, 3, ABSENT),
    gd(1, 3, 'true'),
    gd(1, 1.5, true),
  ];

  it.each(EVENTS.flatMap((e, i) => [[i, 'holding', e] as const, [i, 'closing', e] as const]))(
    'frozen state and event survive #%i on the %s state, accepted or rejected',
    (_i, which, e) => {
      const state = deepFreeze(which === 'holding' ? holding() : closing());
      const frozen = deepFreeze(structuredClone(e));
      const snapshot = canon(state);
      const result = apply(state, frozen);
      expect(canon(state)).toBe(snapshot);
      expect(JSON.stringify(frozen)).toBe(JSON.stringify(e));
      if (result.ok) expect(result.state).not.toBe(state);
    },
  );

  it('the same event on the same state gives the same result twice', () => {
    const state = holding();
    const a = apply(state, gd(1, 3, true));
    const b = apply(state, gd(1, 3, true));
    expect(canonicalJson(a.ok ? a.state : null)).toBe(canonicalJson(b.ok ? b.state : null));
  });

  it('a successful drain does not alias the seats array, a drained seat or the order', () => {
    const state = holding();
    const result = apply(state, gd(1, 3, true));
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.state.seats).not.toBe(state.seats);
    for (const id of [1, 2, 3, 4]) expect(seatOf(result.state, id)).not.toBe(seatOf(state, id));
    expect(lives(state)).toEqual([40, 2, 2, 40]);
    expect([state.monarch, state.initiative]).toEqual([3, 2]);
    expect(result.state.order).toEqual(state.order);
  });
});

// ---------------------------------------------------------------------------------------------
describe('oracle: group_drain and its neighbours against a function written from 4.4.10, 4.5 to 4.8', () => {
  // Park-Miller. The product stays below 2^53 (2147483646 * 48271 = 103661183076066), so every
  // output is exact in a JavaScript number and equal to the Python integer one.
  let seed = 617;
  const next = (): number => {
    seed = (seed * 48271) % 2147483647;
    return seed;
  };
  const pick = <T>(items: readonly T[]): T => items[next() % items.length]!;

  const ids = (n: number): number[] => Array.from({ length: n }, (_, i) => i + 1);
  const PHASES = [
    'active',
    'active',
    'active',
    'active',
    'active',
    'active',
    'active',
    'ending',
    'ending',
    'lobby',
    'finished',
    'abandoned',
  ] as const;
  const COUNTS = [3, 4, 4, 5, 6, 7, 8] as const;
  // Lives of seats in the game: mostly small, a few at the edges of the safe range and one that is
  // not an integer. The unvalidated 0 and -3 are seats in the game at 0 or less (3.5, 4.8).
  const LIVES: unknown[] = [
    40, 40, 40, 40, 40, 40, 25, 25, 10, 10, 5, 5, 3, 3, 2, 2, 1, 0, -3, 7, 20, MAX_SAFE - 4,
    -MAX_SAFE + 2, '40',
  ]; // prettier-ignore
  // Lives of eliminated seats: never read by a drain.
  const OUT_LIVES: unknown[] = [0, -5, 'x', null, true, 12, MAX_SAFE];
  const AMOUNTS: unknown[] = [
    1, 2, 3, 3, 3, 4, 5, 7, 12, 40, 999, 0, -1, 1000, '3', null, true, 1.5, ABSENT,
  ]; // prettier-ignore
  const GAINS: unknown[] = [
    true,
    true,
    true,
    true,
    false,
    false,
    false,
    'true',
    1,
    0,
    null,
    ABSENT,
  ];
  const TYPES = [
    'group_drain', 'group_drain', 'group_drain', 'group_drain',
    'group_drain', 'group_drain', 'group_drain', 'group_drain',
    'life_changed', 'life_changed', 'player_conceded', 'commander_damage',
    'poison_changed', 'turn_passed', 'turn_passed', 'seat_moved',
  ] as const; // prettier-ignore
  const LIFE_DELTAS: unknown[] = [-1, -3, -5, -10, -40, 5, 10, 0, 1000, '1', ABSENT];
  const CD_INDEXES: unknown[] = [0, 0, 0, 1, -1, '0', ABSENT];
  const CD_AMOUNTS: unknown[] = [1, 2, 5, 7, 12, 21, 25, 0, 1000, '5', ABSENT];
  const POISON_DELTAS: unknown[] = [1, 1, 2, 3, 5, 9, 10, -1, -3, 0, 1000, '1', ABSENT];
  const CORRECTIONS: unknown[] = [true, true, true, ABSENT, false];

  const seatPool = (n: number): unknown[] => [
    ...ids(n),
    ...ids(n),
    ...ids(n),
    7,
    0,
    9,
    '2',
    null,
    ABSENT,
  ];
  const sourcePool = (n: number): unknown[] => [ABSENT, ABSENT, ABSENT, null, ...ids(n), 7, 0, '1'];
  const holderPool = (n: number): unknown[] => [null, null, ...ids(n)];

  const BASES = new Map<number, GameState>(COUNTS.map((n) => [n, game({ count: n })]));

  const isInt = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v);
  const isSeatId = (v: unknown): v is number => isInt(v) && v >= 1 && v <= 8;
  const isAbsent = (v: unknown): boolean => v === undefined || v === null;

  interface Step {
    type: string;
    payload: Payload;
  }
  interface Case {
    state: GameState;
    steps: Step[];
    label: string;
  }

  function genStep(count: number): Step {
    const type = pick(TYPES);
    const payload: Payload = {};
    const put = (key: string, value: unknown): void => {
      if (value !== ABSENT) payload[key] = value;
    };
    switch (type) {
      case 'group_drain': {
        const source = pick(sourcePool(count));
        const amount = pick(AMOUNTS);
        const gain = pick(GAINS);
        put('source_seat', source);
        put('amount', amount);
        put('gain', gain);
        break;
      }
      case 'life_changed': {
        const seat = pick(seatPool(count));
        const delta = pick(LIFE_DELTAS);
        const source = pick(sourcePool(count));
        put('seat', seat);
        put('delta', delta);
        put('source_seat', source);
        break;
      }
      case 'player_conceded':
        put('seat', pick(seatPool(count)));
        break;
      case 'commander_damage': {
        const source = pick(seatPool(count));
        const commander = pick(CD_INDEXES);
        const target = pick(seatPool(count));
        const amount = pick(CD_AMOUNTS);
        put('source_seat', source);
        put('commander', commander);
        put('target_seat', target);
        put('amount', amount);
        break;
      }
      case 'poison_changed': {
        const seat = pick(seatPool(count));
        const delta = pick(POISON_DELTAS);
        const source = pick(sourcePool(count));
        put('seat', seat);
        put('delta', delta);
        put('source_seat', source);
        break;
      }
      case 'turn_passed':
        break;
      case 'seat_moved': {
        const from = pick(seatPool(count));
        const to = pick(seatPool(count));
        const correction = pick(CORRECTIONS);
        put('from', from);
        put('to', to);
        put('correction', correction);
        break;
      }
    }
    return { type, payload };
  }

  function build(): Case {
    const phase = pick(PHASES);
    const count = pick(COUNTS);
    const order = ids(count);
    for (let i = next() % 3; i > 0; i--) {
      const a = next() % count;
      const b = next() % count;
      [order[a], order[b]] = [order[b]!, order[a]!];
    }
    const lone = next() % 5 === 0;
    const loneSeat = 1 + (next() % count);
    const out = ids(count).map(() => next() % 4 === 0);
    const active = 1 + (next() % count);
    const first = 1 + (next() % count);
    const round = 1 + (next() % 3);
    const turnNumber = 1 + (next() % 9);
    const monarch = pick(holderPool(count)) as number | null;
    const initiative = pick(holderPool(count)) as number | null;
    const lives = ids(count).map(() => pick(LIVES));
    const outLives = ids(count).map(() => pick(OUT_LIVES));
    const base = BASES.get(count)!;
    const outSeqs = ids(count).map(() => 2 + (next() % (base.last_seq - 1)));
    const outRounds = ids(count).map(() => 1 + (next() % round));
    const seats = base.seats.map((s, i) => {
      const isOut = lone ? s.seat !== loneSeat : out[i]!;
      return {
        ...s,
        life: isOut ? outLives[i] : lives[i],
        ...(isOut
          ? {
              elimination_reason: 'life',
              eliminated_by: null,
              eliminated_at_seq: outSeqs[i],
              eliminated_round: outRounds[i],
              elimination_cause: null,
            }
          : {}),
      } as unknown as Seat;
    });
    const state = inPhase(
      {
        ...base,
        order,
        seats,
        active_seat: active,
        first_seat: first,
        round,
        turn: turnNumber,
        monarch,
        initiative,
      },
      phase,
    );
    const steps = Array.from({ length: 2 + (next() % 5) }, () => genStep(count));
    return {
      state,
      steps,
      label: `${phase} n=${count} order=${order.join('')} active=${active} first=${first} monarch=${monarch} initiative=${initiative} out=${out.map((o) => (o ? 1 : 0)).join('')} lone=${lone ? loneSeat : 0}`,
    };
  }

  /** One token per payload value, the same text in TypeScript and Python. */
  const tok = (v: unknown): string =>
    v === ABSENT ? '-' : typeof v === 'string' ? `s:${v}` : String(v);
  const stepText = (s: Step): string =>
    `${s.type}(${Object.keys(s.payload)
      .sort()
      .map((k) => `${k}=${tok(s.payload[k])}`)
      .join(',')})`;

  // --- the oracle, from the contract's words -------------------------------------------------

  /** The seats after `from` in `order`, cyclically, `from` itself last (4.4.10, "Next seat"). */
  function scanAfter(p: Plain, from: number | null): number[] {
    const at = from === null ? -1 : p.order.indexOf(from);
    return [...p.order.slice(at + 1), ...p.order.slice(0, at + 1)];
  }
  const standingIds = (p: Plain): number[] =>
    p.seats.filter((s) => s.eliminated_at_seq === null).map((s) => s.seat);

  interface Entry {
    seat: number;
    reason: string;
    by: number | null;
    cause: string | null;
  }

  /** 4.5.2, steps 1 to 4, on `p` after the event's own changes (`p.last_seq` is the event's seq). */
  function eliminateIn(p: Plain, entries: Entry[]): void {
    const standing = standingIds(p);
    const applied: number[] = [];
    for (const e of entries) {
      if (!standing.includes(e.seat) || applied.includes(e.seat)) continue;
      applied.push(e.seat);
      const row = p.seats.find((s) => s.seat === e.seat)!;
      row.elimination_reason = e.reason;
      row.eliminated_by = e.by;
      row.elimination_cause = e.cause;
      row.eliminated_at_seq = p.last_seq;
      row.eliminated_round = p.round;
    }
    if (applied.length > 0 && applied.length === standing.length) p.no_winner = true;
    const survivors = standing.filter((id) => !applied.includes(id));
    for (const key of MONARCH_KEYS) {
      const holder = p[key];
      if (holder === null || !applied.includes(holder)) continue;
      if (survivors.length === 0) p[key] = null;
      else if (p.active_seat !== null && survivors.includes(p.active_seat)) p[key] = p.active_seat;
      else p[key] = scanAfter(p, p.active_seat).find((id) => survivors.includes(id)) ?? null;
    }
  }

  /** The expected outcome: an error code, or the expected state. */
  function oracle(before: Plain, type: string, payload: Payload): string | Plain {
    const p = JSON.parse(JSON.stringify(before)) as Plain;
    const row = (id: unknown): PSeat | undefined => p.seats.find((s) => s.seat === id);
    const isOut = (id: unknown): boolean => row(id)!.eliminated_at_seq !== null;
    const live = p.phase === 'active' || p.phase === 'ending';
    const sourceOk = (v: unknown): boolean => isAbsent(v) || isSeatId(v);
    const sourceGiven = (v: unknown): v is number => !isAbsent(v);
    p.last_seq += 1;
    switch (type) {
      case 'group_drain': {
        const { source_seat: source, amount, gain } = payload;
        if (!isSeatId(source) || !isInt(amount) || typeof gain !== 'boolean')
          return 'invalid_payload';
        if (!live) return 'invalid_phase';
        if (row(source) === undefined) return 'unknown_seat';
        if (isOut(source)) return 'seat_eliminated';
        if (amount < 1 || amount > 999) return 'invalid_amount';
        // Who is drained: every seat in the game but the source, read before the event.
        const drained = standingIds(p).filter((id) => id !== source);
        for (const id of drained) {
          const life = row(id)!.life;
          if (!isInt(life) || life - amount < -MAX_SAFE) return 'invalid_amount';
        }
        const total = amount * drained.length;
        const sourceRow = row(source)!;
        if (gain && (!isInt(sourceRow.life) || sourceRow.life + total > MAX_SAFE)) {
          return 'invalid_amount';
        }
        for (const id of drained) row(id)!.life = (row(id)!.life as number) - amount;
        if (gain) sourceRow.life = (sourceRow.life as number) + total;
        const entries: Entry[] = drained
          .filter((id) => (row(id)!.life as number) <= 0)
          .map((id) => ({ seat: id, reason: 'life', by: source, cause: null }));
        eliminateIn(p, entries);
        return p;
      }
      case 'life_changed': {
        const { seat, delta, source_seat: source } = payload;
        if (!isSeatId(seat) || !isInt(delta) || !sourceOk(source)) return 'invalid_payload';
        if (!live) return 'invalid_phase';
        if (row(seat) === undefined || (sourceGiven(source) && row(source) === undefined)) {
          return 'unknown_seat';
        }
        if (isOut(seat) || (sourceGiven(source) && isOut(source))) return 'seat_eliminated';
        if (delta === 0 || Math.abs(delta) > 999) return 'invalid_amount';
        const target = row(seat)!;
        if (!isInt(target.life) || Math.abs(target.life + delta) > MAX_SAFE) {
          return 'invalid_amount';
        }
        target.life += delta;
        if (delta < 0 && target.life <= 0) {
          eliminateIn(p, [
            { seat, reason: 'life', by: sourceGiven(source) ? source : null, cause: null },
          ]);
        }
        return p;
      }
      case 'player_conceded': {
        const { seat } = payload;
        if (!isSeatId(seat)) return 'invalid_payload';
        if (!live) return 'invalid_phase';
        if (row(seat) === undefined) return 'unknown_seat';
        if (isOut(seat)) return 'seat_eliminated';
        eliminateIn(p, [{ seat, reason: 'concession', by: null, cause: null }]);
        return p;
      }
      case 'commander_damage': {
        const { source_seat: s, commander: c, target_seat: t, amount: a } = payload;
        if (!isSeatId(s) || !isSeatId(t) || !isInt(c) || !isInt(a)) return 'invalid_payload';
        if (!live) return 'invalid_phase';
        if (row(s) === undefined || row(t) === undefined) return 'unknown_seat';
        if (isOut(t) || isOut(s)) return 'seat_eliminated';
        if (a < 1 || a > 999) return 'invalid_amount';
        if (c < 0 || c >= row(s)!.commanders.length) return 'unknown_commander';
        const target = row(t)!;
        const threshold = p.settings.commander_damage_threshold as number;
        const key = `${s}:${c}`;
        const tally = (p.commander_damage[String(t)]?.[key] ?? 0) + a;
        if (!isInt(target.life)) return 'invalid_amount';
        if (Math.abs(target.life - a) > MAX_SAFE || tally > MAX_SAFE) return 'invalid_amount';
        p.commander_damage[String(t)] = { ...p.commander_damage[String(t)], [key]: tally };
        target.life -= a;
        if (tally >= threshold) {
          eliminateIn(p, [{ seat: t, reason: 'commander_damage', by: s, cause: null }]);
        } else if (target.life <= 0) {
          eliminateIn(p, [{ seat: t, reason: 'life', by: s, cause: null }]);
        }
        return p;
      }
      case 'poison_changed': {
        const { seat, delta, source_seat: source } = payload;
        if (!isSeatId(seat) || !isInt(delta) || !sourceOk(source)) return 'invalid_payload';
        if (!live) return 'invalid_phase';
        if (row(seat) === undefined || (sourceGiven(source) && row(source) === undefined)) {
          return 'unknown_seat';
        }
        if (isOut(seat) || (sourceGiven(source) && isOut(source))) return 'seat_eliminated';
        if (delta === 0 || Math.abs(delta) > 999) return 'invalid_amount';
        const target = row(seat)!;
        const poison = (target.poison as number) + delta;
        if (poison < 0 || poison > MAX_SAFE) return 'invalid_amount';
        target.poison = poison;
        if (delta > 0 && poison >= (p.settings.poison_threshold as number)) {
          eliminateIn(p, [
            { seat, reason: 'poison', by: sourceGiven(source) ? source : null, cause: null },
          ]);
        }
        return p;
      }
      case 'turn_passed': {
        if (!live) return 'invalid_phase';
        if (standingIds(p).length === 0) return 'invalid_phase';
        const scan = scanAfter(p, p.active_seat);
        const n = scan.find((id) => !isOut(id))!;
        const walked = scan.slice(0, scan.indexOf(n) + 1);
        p.active_seat = n;
        p.turn += 1;
        if (walked.includes(p.first_seat!)) p.round += 1;
        return p;
      }
      case 'seat_moved': {
        const { from, to, correction } = payload;
        if (!isSeatId(from) || !isSeatId(to)) return 'invalid_payload';
        if (!isAbsent(correction) && typeof correction !== 'boolean') return 'invalid_payload';
        const allowed = p.phase === 'lobby' || (live && correction === true);
        if (!allowed) return 'invalid_phase';
        if (row(from) === undefined) return 'unknown_seat';
        if (row(to) === undefined) return 'unknown_seat';
        const a = p.order.indexOf(from);
        const b = p.order.indexOf(to);
        [p.order[a], p.order[b]] = [p.order[b]!, p.order[a]!];
        return p;
      }
    }
    throw new Error(`the oracle has no rule for ${type}`);
  }

  const CASES = 3000;

  it('the generator gives the same numbers as the Python one (Park-Miller, seed 617)', () => {
    seed = 617;
    expect([next(), next(), next(), next(), next(), next()]).toEqual([
      29783207, 998625254, 74211625, 266627179, 491061038, 82869712,
    ]);
    seed = 617;
  });

  it('builds the same first 100 cases as the Python twin (a checksum of their labels and steps)', () => {
    seed = 617;
    let h = 0;
    for (let i = 0; i < 100; i++) {
      const c = build();
      const text = `${c.label}|${c.steps.map(stepText).join(';')}`;
      for (let k = 0; k < text.length; k++) h = (h * 31 + text.charCodeAt(k)) % 2147483647;
    }
    expect(h).toBe(CHECKSUM_OF_FIRST_100_CASES);
    seed = 617;
  });

  it(`agrees with the reducer on ${CASES} generated cases, whole states after every step`, () => {
    seed = 617;
    const seen = new Map<string, number>();
    const bump = (kind: string): void => void seen.set(kind, (seen.get(kind) ?? 0) + 1);
    const mismatches: string[] = [];
    for (let i = 0; i < CASES; i++) {
      const c = build();
      let state = c.state;
      for (const step of c.steps) {
        const beforePlain = plain(state);
        const expected = oracle(beforePlain, step.type, step.payload);
        const result = apply(state, make(step.type, step.payload));
        const actual = result.ok ? canon(result.state) : result.error.code;
        const want = typeof expected === 'string' ? expected : canonicalJson(expected);
        if (actual !== want) {
          if (mismatches.length < 5) {
            mismatches.push(`${c.label} ${stepText(step)}\n  want ${want}\n  got  ${actual}`);
          }
          break;
        }
        if (typeof expected === 'string') {
          bump(`${step.type === 'group_drain' ? 'drain' : 'other'}:${expected}`);
          continue;
        }
        bump(`ok:${step.type}`);
        if (step.type === 'group_drain') classify(bump, beforePlain, expected, step.payload);
        state = (result as { ok: true; state: GameState }).state;
      }
    }
    expect(mismatches).toEqual([]);
    for (const kind of REQUIRED) {
      expect(seen.get(kind) ?? 0, `the generator never produced ${kind}`).toBeGreaterThan(0);
    }
    expect(seen.get('drain:handoff_null') ?? 0, 'a group drain can never null a crown').toBe(0);
    expect(seen.get('drain:no_winner_set') ?? 0, 'a group drain never sets no_winner').toBe(0);
    expect(seen.get('drain:source_out') ?? 0, 'a group drain never eliminates its source').toBe(0);
  });

  /** The outcome class of an accepted group drain, from the oracle's own state. */
  function classify(
    bump: (k: string) => void,
    before: Plain,
    after: Plain,
    payload: Payload,
  ): void {
    const source = payload.source_seat as number;
    const standing = standingIds(before).filter((id) => id !== source);
    const eliminated = after.seats.filter((s) => s.eliminated_at_seq === after.last_seq);
    if (standing.length === 0) bump('drain:no_opponent');
    else if (eliminated.length === 0) bump('drain:none_out');
    else if (eliminated.length === standing.length) bump('drain:all_out');
    if (eliminated.length === 1) bump('drain:one_out');
    if (eliminated.length >= 2) bump('drain:several_out');
    if (eliminated.length >= 2 && eliminated.length < standing.length)
      bump('drain:several_not_all');
    bump(payload.gain === true ? 'drain:gain' : 'drain:no_gain');
    if (before.seats.some((s) => s.eliminated_at_seq !== null && s.seat !== source)) {
      if (standing.length > 0) bump('drain:skips_an_eliminated_opponent');
    }
    if (eliminated.some((s) => s.seat === source)) bump('drain:source_out');
    if (after.no_winner && !before.no_winner) bump('drain:no_winner_set');
    for (const key of MONARCH_KEYS) {
      const was = before[key];
      if (was === null || after[key] === was) continue;
      const lost = after.seats.find((s) => s.seat === was)!;
      if (lost.eliminated_at_seq !== after.last_seq) continue;
      if (after[key] === null) bump('drain:handoff_null');
      else if (after[key] === after.active_seat) bump('drain:handoff_active');
      else bump('drain:handoff_walk');
      bump(`drain:handoff_${key}`);
    }
    if (after.active_seat !== null) {
      const active = after.seats.find((s) => s.seat === after.active_seat);
      if (active?.eliminated_at_seq === after.last_seq) bump('drain:eliminates_the_active_seat');
    }
  }

  const REQUIRED = [
    'ok:group_drain',
    'ok:life_changed',
    'ok:player_conceded',
    'ok:commander_damage',
    'ok:poison_changed',
    'ok:turn_passed',
    'ok:seat_moved',
    'drain:invalid_payload',
    'drain:invalid_phase',
    'drain:unknown_seat',
    'drain:seat_eliminated',
    'drain:invalid_amount',
    'drain:none_out',
    'drain:one_out',
    'drain:several_out',
    'drain:several_not_all',
    'drain:all_out',
    'drain:no_opponent',
    'drain:gain',
    'drain:no_gain',
    'drain:skips_an_eliminated_opponent',
    'drain:handoff_active',
    'drain:handoff_walk',
    'drain:handoff_monarch',
    'drain:handoff_initiative',
    'drain:eliminates_the_active_seat',
  ];
});

// ---------------------------------------------------------------------------------------------
describe('the vectors of S-6.1.7 are named after their content (8.6) and hold the criteria', () => {
  const dir = new URL('../vectors/', import.meta.url);
  const files = readdirSync(dir).filter((f) => /^(accept|reject)-group-drain-.*\.json$/.test(f));
  interface VEvent {
    type: string;
    payload: Record<string, unknown>;
  }
  interface Vector {
    name: string;
    game_id: string;
    settings: Record<string, unknown>;
    events: VEvent[];
    expect: { state?: Plain; error?: { index: number; code: string } };
  }
  const load = (file: string): Vector =>
    JSON.parse(readFileSync(new URL(file, dir), 'utf8')) as Vector;
  /** The state after the first `n` events of a vector (the events are folded, nothing is expected). */
  function stateAfter(v: Vector, n: number): GameState {
    let state = initialState(v.game_id, v.settings as Partial<GameSettings>);
    for (const e of v.events.slice(0, n)) {
      state = run(state, { ...e, game_id: v.game_id } as unknown as EventEnvelope);
    }
    return state;
  }
  const lastDrain = (v: Vector): number => v.events.map((e) => e.type).lastIndexOf('group_drain');
  const seatIn = (p: Plain, id: unknown): PSeat => p.seats.find((s) => s.seat === id)!;
  const standingIn = (p: Plain): number[] => standingIds(p);
  function standingIds(p: Plain): number[] {
    return p.seats.filter((s) => s.eliminated_at_seq === null).map((s) => s.seat);
  }
  const outAtDrain = (p: Plain): number[] =>
    p.seats.filter((s) => s.eliminated_at_seq === p.last_seq).map((s) => s.seat);
  const nextSurvivor = (p: Plain): number | undefined => {
    const at = p.order.indexOf(p.active_seat!);
    const scan = [...p.order.slice(at + 1), ...p.order.slice(0, at + 1)];
    return scan.find((id) => seatIn(p, id).eliminated_at_seq === null);
  };

  /** Per accept vector, what its name promises. `d` is the drain event, `b` the state before it. */
  type Rule = (v: Vector, final: Plain, drain: VEvent, before: Plain) => void;
  const EARLIER: Record<string, string> = {
    life: 'life',
    declared: 'declared',
    'commander-damage': 'commander_damage',
    poison: 'poison',
  };
  const skipRule =
    (kind: string | null): Rule =>
    (_v, final, drain, before) => {
      const out = seatIn(before, 4);
      expect(out.eliminated_at_seq, 'seat 4 was eliminated before the drain').not.toBeNull();
      if (kind !== null) expect(out.elimination_reason).toBe(EARLIER[kind]);
      expect(drain.payload).toMatchObject({ source_seat: 1, amount: 3, gain: true });
      expect(seatIn(final, 4)).toEqual(seatIn(before, 4));
      expect(seatIn(final, 1).life).toBe((seatIn(before, 1).life as number) + 6);
      expect([2, 3].map((id) => seatIn(final, id).life)).toEqual([37, 37]);
      expect(outAtDrain(final)).toEqual([]);
    };
  const handOff =
    (check: (final: Plain, before: Plain, drain: VEvent) => void): Rule =>
    (_v, final, drain, before) => {
      expect(before.monarch !== null || before.initiative !== null).toBe(true);
      for (const key of MONARCH_KEYS) {
        if (before[key] === null) continue;
        expect(final[key], `${key} of the eliminated holder moved`).not.toBeNull();
      }
      check(final, before, drain);
    };

  const RULES: Record<string, Rule> = {
    'amount-1-is-the-smallest-drain': (_v, final, d) => {
      expect(d.payload.amount).toBe(1);
      expect(final.seats.map((s) => s.life)).toEqual([43, 39, 39, 39]);
    },
    'amount-999-takes-every-opponent-far-below-zero': (_v, final, d) => {
      expect(d.payload.amount).toBe(999);
      expect(final.seats.map((s) => s.life)).toEqual([3037, -959, -959, -959]);
      expect(outAtDrain(final)).toEqual([2, 3, 4]);
    },
    'an-earlier-elimination-keeps-its-own-seq-while-several-more-share-a-new-one': (
      _v,
      final,
      _d,
      before,
    ) => {
      const earlier = before.seats.filter((s) => s.eliminated_at_seq !== null);
      expect(earlier.length).toBeGreaterThanOrEqual(1);
      for (const s of earlier) {
        expect(seatIn(final, s.seat)).toEqual(s);
        expect(s.eliminated_at_seq).toBeLessThan(final.last_seq);
      }
      expect(outAtDrain(final).length).toBeGreaterThanOrEqual(2);
    },
    'an-eliminated-opponent-is-skipped-and-not-counted-in-the-gain': skipRule(null),
    'an-opponent-eliminated-by-life-loss-is-skipped-and-not-counted-in-the-gain': skipRule('life'),
    'an-opponent-eliminated-by-a-host-elimination-is-skipped-and-not-counted-in-the-gain':
      skipRule('declared'),
    'an-opponent-eliminated-by-commander-damage-is-skipped-and-not-counted-in-the-gain':
      skipRule('commander-damage'),
    'an-opponent-eliminated-by-poison-is-skipped-and-not-counted-in-the-gain': skipRule('poison'),
    'changes-nothing-but-life-and-the-elimination-fields': (v, final, _d, before) => {
      expect(v.events.map((e) => e.type)).toEqual(
        expect.arrayContaining(['commander_damage', 'poison_changed', 'commander_cast']),
      );
      const strip = (p: Plain): string => {
        const copy = JSON.parse(JSON.stringify(p)) as Record<string, unknown> & { seats: PSeat[] };
        for (const s of copy.seats)
          for (const k of DRAIN_SEAT_KEYS) delete (s as never as Payload)[k];
        for (const k of DRAIN_TOP_KEYS) delete copy[k];
        return canonicalJson(copy);
      };
      expect(strip(final)).toBe(strip(before));
      expect(final.last_seq).toBe(before.last_seq + 1);
    },
    'every-opponent-eliminated-at-once-the-source-stands-and-no-winner-stays-false': (
      _v,
      final,
      d,
    ) => {
      expect(standingIn(final)).toEqual([d.payload.source_seat]);
      expect(outAtDrain(final)).toHaveLength(3);
      expect(final.no_winner).toBe(false);
    },
    'gain-false-at-the-top-of-the-safe-range-is-valid': (v, final, d) => {
      expect(v.settings.starting_life).toBe(MAX_SAFE);
      expect(d.payload.gain).toBe(false);
      expect(final.seats.map((s) => s.life)).toEqual([
        MAX_SAFE,
        MAX_SAFE - 3,
        MAX_SAFE - 3,
        MAX_SAFE - 3,
      ]);
    },
    'hand-off-a-holder-that-is-not-eliminated-keeps-it': (_v, final, d, before) => {
      const keeper = MONARCH_KEYS.find(
        (k) => before[k] !== null && before[k] === d.payload.source_seat,
      );
      expect(keeper, 'a crown held by a seat that stands').toBeDefined();
      expect(final[keeper!]).toBe(before[keeper!]);
      expect(outAtDrain(final).length).toBeGreaterThanOrEqual(1);
    },
    'hand-off-both-holders-out-the-active-source-takes-them': handOff((final, before, d) => {
      expect(d.payload.source_seat).toBe(final.active_seat);
      for (const key of MONARCH_KEYS) {
        expect(outAtDrain(final)).toContain(before[key]);
        expect(final[key]).toBe(d.payload.source_seat);
      }
    }),
    'hand-off-every-opponent-out-including-the-active-seat-the-crowns-go-to-the-only-survivor':
      handOff((final, _before, d) => {
        expect(outAtDrain(final)).toContain(final.active_seat);
        expect(standingIn(final)).toEqual([d.payload.source_seat]);
        for (const key of MONARCH_KEYS) expect(final[key]).toBe(d.payload.source_seat);
      }),
    'hand-off-the-active-opponent-that-survives-takes-the-crowns': handOff((final, before, d) => {
      expect(final.active_seat).not.toBe(d.payload.source_seat);
      expect(standingIn(final)).toContain(final.active_seat);
      for (const key of MONARCH_KEYS) {
        expect(outAtDrain(final)).toContain(before[key]);
        expect(final[key]).toBe(final.active_seat);
      }
    }),
    'hand-off-the-active-seat-out-with-the-holders-the-next-survivor-takes-them': handOff(
      (final, before) => {
        expect(outAtDrain(final)).toContain(final.active_seat);
        for (const key of MONARCH_KEYS) {
          expect(outAtDrain(final)).toContain(before[key]);
          expect(final[key]).toBe(nextSurvivor(final));
        }
      },
    ),
    'hand-off-the-scan-skips-eliminated-seats-and-wraps-to-the-start-of-the-order': handOff(
      (final, before) => {
        const at = final.order.indexOf(final.active_seat!);
        expect(outAtDrain(final)).toContain(final.active_seat);
        for (const key of MONARCH_KEYS) {
          expect(outAtDrain(final)).toContain(before[key]);
          expect(final[key]).toBe(nextSurvivor(final));
          expect(final.order.indexOf(final[key]!), 'the scan wrapped').toBeLessThan(at);
        }
        // The seat after the active one in the order is out too, so the scan really skipped it.
        expect(
          seatIn(final, final.order[(at + 1) % final.order.length]).eliminated_at_seq,
        ).not.toBeNull();
      },
    ),
    'ignores-unknown-payload-keys': (_v, _final, d) => {
      expect(
        Object.keys(d.payload).filter((k) => !['source_seat', 'amount', 'gain'].includes(k)),
      ).not.toEqual([]);
    },
    'no-opponent-left-is-a-valid-no-op': (_v, final, d, before) => {
      expect(standingIn(before)).toEqual([d.payload.source_seat]);
      expect(canonicalJson({ ...final, last_seq: 0 })).toBe(
        canonicalJson({ ...before, last_seq: 0 }),
      );
      expect(final.last_seq).toBe(before.last_seq + 1);
    },
    'several-opponents-eliminated-together-leave-the-source-alone': (_v, final, d) => {
      expect(outAtDrain(final).length).toBeGreaterThanOrEqual(2);
      expect(standingIn(final)).toEqual([d.payload.source_seat]);
      expect(final.no_winner).toBe(false);
    },
    'several-opponents-eliminated-together-share-the-seq-while-another-survives': (_v, final) => {
      expect(outAtDrain(final).length).toBeGreaterThanOrEqual(2);
      expect(standingIn(final).length).toBeGreaterThanOrEqual(2);
      expect(final.no_winner).toBe(false);
    },
    'the-source-need-not-be-the-active-seat': (_v, final, d) => {
      expect(d.payload.source_seat).not.toBe(final.active_seat);
    },
    'unvalidated-starting-life-0-the-opponents-are-eliminated-by-the-drain': (v, final, d) => {
      expect(v.settings.starting_life).toBe(0);
      expect(outAtDrain(final)).toEqual([2, 3, 4]);
      expect(final.seats.map((s) => s.life)).toEqual([3, -1, -1, -1]);
      expect(d.payload.amount).toBe(1);
    },
    'with-gain-each-opponent-loses-3-and-the-source-gains-9': (_v, final, d) => {
      expect(d.payload).toMatchObject({ source_seat: 1, amount: 3, gain: true });
      expect(final.seats.map((s) => s.life)).toEqual([49, 37, 37, 37]);
    },
    'without-gain-opponents-are-eliminated-and-the-source-keeps-its-life': (
      _v,
      final,
      d,
      before,
    ) => {
      expect(d.payload.gain).toBe(false);
      expect(outAtDrain(final).length).toBeGreaterThanOrEqual(2);
      expect(seatIn(final, 1).life).toBe(seatIn(before, 1).life);
    },
    'without-gain-the-source-keeps-its-life': (_v, final, d) => {
      expect(d.payload).toMatchObject({ source_seat: 1, amount: 3, gain: false });
      expect(final.seats.map((s) => s.life)).toEqual([40, 37, 37, 37]);
    },
    'eliminating-the-active-seat-then-turn-passed-moves-to-the-next-survivor': (v, final) => {
      const at = lastDrain(v);
      const drained = stateAfter(v, at + 1);
      expect(outAtDrain(plain(drained))).toContain(drained.active_seat);
      expect(v.events[v.events.length - 1]!.type).toBe('turn_passed');
      expect(final.active_seat).not.toBe(drained.active_seat);
      expect(final.turn).toBe(drained.turn + 1);
    },
    'eliminating-the-first-seat-and-another-the-round-goes-up-when-play-passes-the-first-seats-place':
      (v, final) => {
        const at = lastDrain(v);
        const drained = plain(stateAfter(v, at + 1));
        expect(outAtDrain(drained)).toContain(drained.first_seat);
        expect(v.events.slice(at + 1).every((e) => e.type === 'turn_passed')).toBe(true);
        expect(v.events.length - at - 1).toBe(3);
        expect(final.round).toBe(drained.round + 1);
      },
    'every-opponent-eliminated-then-the-last-seat-conceding-is-a-full-draw': (v, final, d) => {
      expect(v.events[v.events.length - 1]!.type).toBe('player_conceded');
      expect(final.no_winner).toBe(true);
      expect(standingIn(final)).toEqual([]);
      expect(seatIn(final, d.payload.source_seat).elimination_reason).toBe('concession');
      const drained = plain(stateAfter(v, lastDrain(v) + 1));
      expect(drained.no_winner).toBe(false);
    },
    'a-second-drain-after-every-opponent-is-out-is-a-no-op': (v, final, d, before) => {
      expect(v.events.filter((e) => e.type === 'group_drain')).toHaveLength(2);
      expect(standingIn(before)).toEqual([d.payload.source_seat]);
      expect(canonicalJson({ ...final, last_seq: 0 })).toBe(
        canonicalJson({ ...before, last_seq: 0 }),
      );
    },
    'seats-eliminated-by-an-earlier-drain-keep-their-seq-and-are-skipped-by-the-next': (
      v,
      final,
      _d,
      before,
    ) => {
      expect(v.events.filter((e) => e.type === 'group_drain')).toHaveLength(2);
      const earlier = before.seats.filter((s) => s.eliminated_at_seq !== null);
      expect(earlier.length).toBeGreaterThanOrEqual(1);
      for (const s of earlier) expect(seatIn(final, s.seat)).toEqual(s);
      expect(seatIn(before, earlier[0]!.seat).elimination_reason).toBe('life');
      expect(seatIn(before, earlier[0]!.seat).eliminated_at_seq).toBe(before.last_seq);
    },
    'the-seats-it-eliminates-get-the-round-of-the-drain': (v, final, d, before) => {
      expect(final.round).toBeGreaterThanOrEqual(2);
      const earlier = before.seats.filter((s) => s.eliminated_at_seq !== null);
      expect(earlier.length).toBeGreaterThanOrEqual(1);
      for (const s of earlier) {
        expect(s.eliminated_round).toBe(1);
        expect(seatIn(final, s.seat)).toEqual(s);
      }
      expect(outAtDrain(final).length).toBeGreaterThanOrEqual(2);
      for (const id of outAtDrain(final)) {
        expect(seatIn(final, id).eliminated_round).toBe(final.round);
      }
      expect(v.events.filter((e) => e.type === 'turn_passed').length).toBeGreaterThanOrEqual(1);
      expect(d.payload.gain).toBe(true);
    },
  };

  /** The code each reject vector's name promises (the part after the family prefix). */
  const REJECT_CODES: Array<[RegExp, string]> = [
    [/^amount-(0|1000|negative)$/, 'invalid_amount'],
    [/^amount-(absent|null|a-string|a-fraction)$/, 'invalid_payload'],
    [/^gain-(absent|null|a-number|a-string)$/, 'invalid_payload'],
    [/^source-seat-(0|9|a-string|absent|null)$/, 'invalid_payload'],
    [/^source-seat-eliminated(-is-checked-before-the-amount)?$/, 'seat_eliminated'],
    [/^source-seat-eliminated-by-/, 'seat_eliminated'],
    [/^unknown-source-seat$/, 'unknown_seat'],
    [/^unknown-seat-is-checked-before-the-amount$/, 'unknown_seat'],
    [/^in-the-lobby$/, 'invalid_phase'],
    [/^the-phase-is-checked-before-the-seat$/, 'invalid_phase'],
    [/^shape-is-checked-before-the-phase$/, 'invalid_payload'],
    [
      /^(a-drained-seat-leaves-the-safe-range-below|a-drained-seat-life-that-is-not-an-integer|the-gain-leaves-the-safe-range)$/,
      'invalid_amount',
    ],
  ];

  it('finds the vectors of the story: at least 63 (48 of the implementation and 15 added here)', () => {
    expect(files.length).toBeGreaterThanOrEqual(63);
  });

  it('every accept vector has a rule below and every rule has a vector', () => {
    const accepts = files
      .filter((f) => f.startsWith('accept-'))
      .map((f) => f.replace(/^accept-group-drain-/, '').replace(/\.json$/, ''));
    expect([...accepts].sort()).toEqual(Object.keys(RULES).sort());
  });

  it.each(files)('%s', (file) => {
    const v = load(file);
    const stem = file.replace(/\.json$/, '');
    expect(v.name).toBe(stem);
    const short = stem.replace(/^(accept|reject)-group-drain-/, '');
    if (stem.startsWith('accept-')) {
      const final = v.expect.state!;
      expect(final).toBeDefined();
      const at = lastDrain(v);
      expect(at, 'an applied group_drain event').toBeGreaterThanOrEqual(0);
      const drain = v.events[at]!;
      const before = plain(stateAfter(v, at));
      const rule = RULES[short];
      expect(rule, `no rule for ${short}`).toBeDefined();
      rule!(v, final, drain, before);
    } else {
      expect(v.expect.error).toBeDefined();
      const { index, code } = v.expect.error!;
      expect(v.events[index]!.type).toBe('group_drain');
      expect(index).toBe(v.events.length - 1);
      const promised = REJECT_CODES.find(([re]) => re.test(short))?.[1];
      expect(promised, `no code is promised by the name ${short}`).toBeDefined();
      expect(code).toBe(promised);
      const p = v.events[index]!.payload;
      const before = v.events.slice(0, index);
      const started = before.some((e) => e.type === 'game_started');
      const field = (k: string): unknown => (k in p ? p[k] : ABSENT);
      const probes: Record<string, () => boolean> = {
        'amount-0': () => field('amount') === 0,
        'amount-1000': () => field('amount') === 1000,
        'amount-negative': () =>
          typeof p.amount === 'number' && Number.isInteger(p.amount) && p.amount < 0,
        'amount-absent': () => field('amount') === ABSENT,
        'amount-null': () => field('amount') === null,
        'amount-a-string': () => typeof p.amount === 'string',
        'amount-a-fraction': () => typeof p.amount === 'number' && !Number.isInteger(p.amount),
        'gain-absent': () => field('gain') === ABSENT,
        'gain-null': () => field('gain') === null,
        'gain-a-number': () => typeof p.gain === 'number',
        'gain-a-string': () => typeof p.gain === 'string',
        'source-seat-0': () => p.source_seat === 0,
        'source-seat-9': () => p.source_seat === 9,
        'source-seat-a-string': () => typeof p.source_seat === 'string',
        'source-seat-absent': () => field('source_seat') === ABSENT,
        'source-seat-null': () => field('source_seat') === null,
        'unknown-source-seat': () =>
          typeof p.source_seat === 'number' &&
          p.source_seat >= 1 &&
          p.source_seat <= 8 &&
          !before.some((e) => e.type === 'seat_joined' && e.payload.seat === p.source_seat),
        'unknown-seat-is-checked-before-the-amount': () =>
          !before.some((e) => e.type === 'seat_joined' && e.payload.seat === p.source_seat) &&
          typeof p.amount === 'number' &&
          (p.amount < 1 || p.amount > 999),
        'in-the-lobby': () => !started,
        'the-phase-is-checked-before-the-seat': () =>
          !started &&
          !before.some((e) => e.type === 'seat_joined' && e.payload.seat === p.source_seat),
        'shape-is-checked-before-the-phase': () => !started && field('gain') === ABSENT,
        'source-seat-eliminated-is-checked-before-the-amount': () =>
          typeof p.amount === 'number' && (p.amount < 1 || p.amount > 999),
        'the-gain-leaves-the-safe-range': () =>
          p.gain === true && v.settings.starting_life === MAX_SAFE,
        'a-drained-seat-leaves-the-safe-range-below': () => v.settings.starting_life === -MAX_SAFE,
        'a-drained-seat-life-that-is-not-an-integer': () =>
          typeof v.settings.starting_life === 'string',
      };
      const probe = probes[short];
      if (probe !== undefined) expect(probe(), `the content of ${short}`).toBe(true);
      else expect(short).toMatch(/^source-seat-eliminated(-by-.*)?$/);
      if (/^source-seat-eliminated/.test(short)) {
        const seat = p.source_seat;
        const kinds = [
          'player_conceded',
          'player_eliminated',
          'life_changed',
          'commander_damage',
          'poison_changed',
          'group_drain',
        ];
        const killed = stateAfter(v, index);
        expect(
          seatIn(plain(killed), seat).eliminated_at_seq,
          'the source was eliminated by an earlier event',
        ).not.toBeNull();
        expect(before.some((e) => kinds.includes(e.type))).toBe(true);
        const how = /-by-(.*)$/.exec(short)?.[1];
        if (how !== undefined) {
          const reason: Record<string, string> = {
            'a-host-declaration': 'declared',
            'life-loss': 'life',
            'commander-damage': 'commander_damage',
            poison: 'poison',
            'an-earlier-group-drain': 'life',
          };
          expect(reason[how], `a kind for ${how}`).toBeDefined();
          expect(seatIn(plain(killed), seat).elimination_reason).toBe(reason[how]);
          if (how === 'an-earlier-group-drain') {
            expect(before.filter((e) => e.type === 'group_drain')).toHaveLength(1);
          }
        }
      }
    }
  });

  it('criterion 1 vectors: 4 seats at 40, {1, 3, true} gives 49, 37, 37, 37 and gain false keeps 40', () => {
    const a = load(
      'accept-group-drain-with-gain-each-opponent-loses-3-and-the-source-gains-9.json',
    );
    expect(a.events.filter((e) => e.type === 'group_drain').map((e) => e.payload)).toEqual([
      { source_seat: 1, amount: 3, gain: true },
    ]);
    expect(a.expect.state!.seats.map((s) => s.life)).toEqual([49, 37, 37, 37]);
    const b = load('accept-group-drain-without-gain-the-source-keeps-its-life.json');
    expect(b.expect.state!.seats.map((s) => s.life)).toEqual([40, 37, 37, 37]);
  });

  it('criterion 2 vectors: seat 4 eliminated by each kind that exists, then {1, 3, true}: 37, 37, 46', () => {
    const stems = [
      'an-eliminated-opponent',
      'an-opponent-eliminated-by-life-loss',
      'an-opponent-eliminated-by-a-host-elimination',
      'an-opponent-eliminated-by-commander-damage',
      'an-opponent-eliminated-by-poison',
    ];
    const reasons: string[] = [];
    for (const stem of stems) {
      const v = load(`accept-group-drain-${stem}-is-skipped-and-not-counted-in-the-gain.json`);
      const final = v.expect.state!;
      expect([1, 2, 3].map((id) => seatIn(final, id).life)).toEqual([46, 37, 37]);
      reasons.push(seatIn(final, 4).elimination_reason!);
    }
    expect(reasons).toEqual(['concession', 'life', 'declared', 'commander_damage', 'poison']);
  });

  it('criterion 3 vectors: seats 2 and 3 at 2 life are eliminated together by seat 1 at the seq of the event', () => {
    for (const stem of [
      'several-opponents-eliminated-together-leave-the-source-alone',
      'several-opponents-eliminated-together-share-the-seq-while-another-survives',
    ]) {
      const v = load(`accept-group-drain-${stem}.json`);
      const final = v.expect.state!;
      const lifeEvents = v.events.filter((e) => e.type === 'life_changed').map((e) => e.payload);
      expect(lifeEvents).toEqual([
        { seat: 2, delta: -38 },
        { seat: 3, delta: -38 },
      ]);
      for (const id of [2, 3]) {
        expect(seatIn(final, id)).toMatchObject({
          life: -1,
          elimination_reason: 'life',
          eliminated_by: 1,
          eliminated_at_seq: final.last_seq,
        });
      }
      expect(final.no_winner).toBe(false);
      expect(final.winner_seat).toBeNull();
    }
  });

  it('the kinds of task T-6.1.7.3 each have a vector', () => {
    const has = (re: RegExp): boolean => files.some((f) => re.test(f));
    expect(has(/^accept-group-drain-with-gain-/)).toBe(true);
    expect(has(/^accept-group-drain-without-gain-/)).toBe(true);
    expect(has(/^accept-group-drain-an-.*eliminated.*-is-skipped/)).toBe(true);
    expect(has(/^accept-group-drain-several-opponents-eliminated-together-/)).toBe(true);
    expect(has(/^accept-group-drain-every-opponent-eliminated-at-once-/)).toBe(true);
    expect(has(/^accept-group-drain-no-opponent-left-/)).toBe(true);
    expect(has(/^reject-group-drain-amount-0\.json$/)).toBe(true);
    expect(has(/^reject-group-drain-amount-1000\.json$/)).toBe(true);
  });

  it('the multi-seat vectors S-6.1.3 owed exist, and a drain followed by turn_passed has vectors', () => {
    const has = (re: RegExp): boolean => files.some((f) => re.test(f));
    expect(has(/^accept-group-drain-several-opponents-eliminated-together-/)).toBe(true);
    expect(has(/^accept-group-drain-an-earlier-elimination-keeps-its-own-seq-/)).toBe(true);
    expect(has(/then-turn-passed|the-round-goes-up-when-play-passes/)).toBe(true);
  });
});
