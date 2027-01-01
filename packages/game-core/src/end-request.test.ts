import { describe, expect, it } from 'vitest';

import { drawingSeats } from './elimination';
import { activeGame, make, run } from './lobby.test.helpers';

const concede = (seat: number) => make('player_conceded', { seat });
const draw = () => make('game_end_requested', { no_winner: true });

describe('drawingSeats (CONTRACT.md 4.5.2, 4.9)', () => {
  it('is empty unless no_winner', () => {
    expect(drawingSeats(run(activeGame(2), concede(1)))).toEqual([]);
  });

  it('is the seats still standing after a requested draw', () => {
    expect(drawingSeats(run(activeGame(4), concede(4), draw()))).toEqual([1, 2, 3]);
  });

  it('is the seats of the last elimination when nobody stands', () => {
    expect(drawingSeats(run(activeGame(2), concede(1), concede(2)))).toEqual([2]);
  });
});
