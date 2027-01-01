import { describe, expect, it } from 'vitest';
import { describeEvent } from './describe-event';
import { make, seated } from './lobby.test.helpers';
import { initialState } from './state';
import type { EventEnvelope, GameState } from './types';
import { canRevert, revertOf, undoTarget } from './undo';

/** A stored event by player `by`. */
const event = (
  seq: number,
  type: string,
  payload: Record<string, unknown>,
  by = 'p1',
): EventEnvelope => ({
  ...make(type, payload),
  seq,
  actor: { kind: 'player', player_id: by },
});
const life = (seq: number, by = 'p1') => event(seq, 'life_changed', { seat: 1, delta: 1 }, by);
const state = (extra: Partial<GameState> = {}): GameState => ({
  ...initialState('00000000-0000-4000-8000-000000000001'),
  phase: 'active',
  ...extra,
});
/** The state at the end of `log`. */
const after = (log: EventEnvelope[], extra: Partial<GameState> = {}) =>
  state({ last_seq: log.at(-1)!.seq!, ...extra });
const player = { role: 'player' as const, playerId: 'p1' };
const host = { role: 'host' as const, playerId: 'h' };

describe('canRevert', () => {
  const own = Array.from({ length: 11 }, (_, i) => life(i + 1));

  it('allows a player their own 10 most recent events and not the 11th', () => {
    expect(canRevert(after(own), own, player, 2)).toBe(true);
    expect(canRevert(after(own), own, player, 1)).toBe(false);
  });

  it("refuses another player's event to a player, and allows it to the host", () => {
    const log = [life(1, 'p2')];
    expect(canRevert(after(log), log, player, 1)).toBe(false);
    expect(canRevert(after(log), log, host, 1)).toBe(true);
  });

  it("allows the host the game's last 10, and their own last 10 beyond them", () => {
    const log = [life(1, 'h'), ...Array.from({ length: 11 }, (_, i) => life(i + 2, 'p2'))];
    expect(canRevert(after(log), log, host, 1)).toBe(true);
    expect(canRevert(after(log), log, host, 2)).toBe(false);
    expect(canRevert(after(log), log, host, 3)).toBe(true);
  });

  it('judges a redo as the original event', () => {
    const log = [life(1, 'p2'), event(2, 'event_reverted', { target_seq: 1 }, 'p1')];
    expect(canRevert(after(log, { reverted: [1] }), log, player, 2)).toBe(false);
    expect(canRevert(after(log, { reverted: [1] }), log, host, 2)).toBe(true);
  });

  it('refuses seat rows, what set the game up, reverted events and closed games', () => {
    const log = [
      event(1, 'settings_changed', {}),
      event(2, 'game_started', { first_seat: 1 }),
      event(3, 'seat_left', { seat: 2 }),
      life(4),
    ];
    for (const seq of [1, 2, 3]) expect(canRevert(after(log), log, host, seq)).toBe(false);
    expect(canRevert(after(log, { reverted: [4] }), log, host, 4)).toBe(false);
    expect(canRevert(after(log, { phase: 'finished' }), log, host, 4)).toBe(false);
    expect(canRevert(after(log), log, { role: 'spectator', playerId: 'p1' }, 4)).toBe(false);
  });
});

describe('undoTarget', () => {
  it("is the caller's latest event still in effect, never a revert or another's", () => {
    const log = [life(1), life(2), event(3, 'event_reverted', { target_seq: 2 }), life(4, 'p2')];
    expect(undoTarget(after(log, { reverted: [2] }), log, player)).toBe(1);
    const others = [life(1, 'p2')];
    expect(undoTarget(after(others), others, player)).toBeNull();
  });
});

describe('a history that does not reach the state', () => {
  it.each([
    ['ends early', [life(1), life(2)]],
    ['is empty', []],
  ])('offers nothing when it %s', (_, log) => {
    const ahead = state({ last_seq: 3 });
    expect(undoTarget(ahead, log, player)).toBeNull();
    expect(canRevert(ahead, log, host, 2)).toBe(false);
  });
});

describe('revertOf', () => {
  it('is the revert in effect, not one that was itself reverted', () => {
    const log = [
      life(1),
      event(2, 'event_reverted', { target_seq: 1 }, 'p1'),
      event(3, 'event_reverted', { target_seq: 2 }, 'p1'),
      event(4, 'event_reverted', { target_seq: 1 }, 'h'),
    ];
    expect(revertOf(state({ reverted: [1, 2] }), log, 1)?.seq).toBe(4);
    expect(revertOf(state(), log, 1)).toBeNull();
  });
});

describe('describeEvent', () => {
  const table: GameState = { ...seated(2) };
  table.seats = table.seats.map((s) => ({
    ...s,
    name: s.seat === 1 ? 'Alice' : 'Bob',
    commanders: [{ card_id: null, name: s.seat === 1 ? 'Atraxa' : '' }],
  }));

  it.each([
    [
      'commander_damage',
      { source_seat: 1, commander: 0, target_seat: 2, amount: 7 },
      'Alice → Bob: 7 commander damage (Atraxa)',
    ],
    ['life_changed', { seat: 2, delta: -5, source_seat: 1 }, 'Alice → Bob: −5 life'],
    ['life_changed', { seat: 1, delta: 5 }, 'Alice: +5 life'],
    ['commander_cast', { seat: 2, commander: 0, delta: 1 }, 'Bob: cast Commander'],
    ['player_conceded', { seat: 2 }, 'Bob conceded'],
    [
      'group_drain',
      { source_seat: 1, amount: 3, gain: false },
      'Alice: drain 3 from each opponent',
    ],
    [
      'group_drain',
      { source_seat: 1, amount: 3, gain: true },
      'Alice: drain 3 from each opponent and gain',
    ],
  ])('puts %s in plain words', (type, payload, words) => {
    expect(describeEvent(event(1, type, payload), table)).toBe(words);
  });

  it('names what a revert took back', () => {
    const log = [life(1)];
    const revert = event(2, 'event_reverted', { target_seq: 1 });
    expect(describeEvent(revert, table, log)).toBe('Reverted: Alice: +1 life');
  });
});
