// S-6.4.3: which seats a client may change.
import { describe, expect, it } from 'vitest';
import { canChangeLife } from './permissions';
import { initialState } from './state';
import type { GameState, Seat } from './types';

const game = (trust: 'casual' | 'strict', extra: Partial<GameState> = {}): GameState => {
  const base = initialState('g');
  return {
    ...base,
    phase: 'active',
    settings: { ...base.settings, trust_mode: trust },
    seats: [1, 2].map((seat) => ({ seat, elimination_reason: null }) as Seat),
    ...extra,
  };
};

describe('canChangeLife', () => {
  it('lets every seated player change every seat in a casual game', () => {
    expect(canChangeLife(game('casual'), 'player', 1, 2)).toBe(true);
  });

  it('limits a player to their own seat in a strict game, but not the host', () => {
    expect(canChangeLife(game('strict'), 'player', 1, 1)).toBe(true);
    expect(canChangeLife(game('strict'), 'player', 1, 2)).toBe(false);
    expect(canChangeLife(game('strict'), 'host', null, 2)).toBe(true);
  });

  it('lets no spectator, closed game or eliminated seat be changed', () => {
    expect(canChangeLife(game('casual'), 'spectator', null, 1)).toBe(false);
    expect(canChangeLife(game('casual'), null, null, 1)).toBe(false);
    expect(canChangeLife(game('casual', { phase: 'lobby' }), 'host', 1, 1)).toBe(false);
    expect(canChangeLife(game('casual', { phase: 'finished' }), 'host', 1, 1)).toBe(false);
    const out = game('casual');
    out.seats[0] = { ...out.seats[0]!, elimination_reason: 'life' };
    expect(canChangeLife(out, 'host', 1, 1)).toBe(false);
  });
});
