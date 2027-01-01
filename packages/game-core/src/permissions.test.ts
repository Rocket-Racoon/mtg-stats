// S-6.4.3 and S-6.4.6: what a client may offer to do.
import { describe, expect, it } from 'vitest';
import { canChangeLife, canConcede, canPassTurn } from './permissions';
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

describe('canPassTurn', () => {
  const state = game('casual', { active_seat: 1 });

  it('lets the active player and the host pass, and nobody else', () => {
    expect(canPassTurn(state, 'player', 1)).toBe(true);
    expect(canPassTurn(state, 'host', null)).toBe(true);
    expect(canPassTurn(state, 'player', 2)).toBe(false);
    expect(canPassTurn(state, 'spectator', null)).toBe(false);
    expect(canPassTurn(state, null, 1)).toBe(false);
  });

  it('is only for an active game', () => {
    expect(canPassTurn(game('casual', { phase: 'ending' }), 'host', 1)).toBe(false);
  });
});

describe('canConcede', () => {
  it('is for the own seat only, while it is still in an active game', () => {
    expect(canConcede(game('casual'), 'player', 1, 1)).toBe(true);
    expect(canConcede(game('casual'), 'host', 1, 1)).toBe(true);
    expect(canConcede(game('casual'), 'host', 1, 2)).toBe(false);
    expect(canConcede(game('casual'), 'spectator', 1, 1)).toBe(false);
    expect(canConcede(game('casual', { phase: 'ending' }), 'player', 1, 1)).toBe(false);
    const out = game('casual');
    out.seats[0] = { ...out.seats[0]!, elimination_reason: 'concession' };
    expect(canConcede(out, 'player', 1, 1)).toBe(false);
  });
});
