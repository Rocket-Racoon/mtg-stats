import { describe, expect, it } from 'vitest';

import { canDealFrom } from './permissions';
import { initialState } from './state';
import type { GameState, Seat } from './types';

const table = (extra: Partial<GameState> = {}): GameState => ({
  ...initialState('game-1'),
  phase: 'active',
  seats: [1, 2].map((seat) => ({ seat, elimination_reason: null }) as Seat),
  ...extra,
});

describe('canDealFrom', () => {
  it('lets a player deal from their own seat only', () => {
    expect(canDealFrom(table(), 'player', 1, 1)).toBe(true);
    expect(canDealFrom(table(), 'player', 1, 2)).toBe(false);
  });

  it('lets the host deal from any seat only when one device runs the table', () => {
    expect(canDealFrom(table(), 'host', 1, 2)).toBe(false);
    expect(canDealFrom(table({ control_mode: 'host_all' }), 'host', 1, 2)).toBe(true);
  });

  it('refuses spectators, eliminated sources and games that are not running', () => {
    expect(canDealFrom(table(), 'spectator', null, 1)).toBe(false);
    expect(canDealFrom(table({ phase: 'lobby' }), 'player', 1, 1)).toBe(false);
    const out = table();
    out.seats[0]!.elimination_reason = 'concession';
    expect(canDealFrom(out, 'player', 1, 1)).toBe(false);
  });
});
