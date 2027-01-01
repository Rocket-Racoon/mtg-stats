// S-6.4.1: the virtual table for 2 to 8 seats, through the real route table with a fake socket.
// jsdom does no layout, so the "no overlap, no scrolling" and font-size criteria are checked on the
// grid slots and the stylesheet; measured sizes belong to a browser test.
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { initialState, type GameState, type Seat } from '@mtg-stats/game-core';
import { act, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { GRID_SIZE, SEAT_SPAN, seatSlots } from '../games/table/seat-slots';
import { group, mountApp, stubWorld } from '../test/playgroups-api';

const css = readFileSync(
  resolve(dirname(fileURLToPath(import.meta.url)), '../games/table/table.css'),
  'utf8',
);

class FakeWebSocket {
  static readonly OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  constructor(readonly url: string) {
    FakeWebSocket.instances.push(this);
  }

  send() {}
  close() {}

  receive(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

const NAMES = ['Ana', 'Alice', 'Bo', 'Cy', 'Di', 'Eve', 'Fay', 'Gus'];

const seat = (id: number, extra: Partial<Seat> = {}): Seat => ({
  seat: id,
  player_id: `p${id}`,
  name: NAMES[id - 1]!,
  deck_version_id: null,
  commanders: [{ card_id: null, name: '' }],
  life: 40,
  poison: 0,
  energy: 0,
  experience: 0,
  commander_cast: [0],
  elimination_reason: null,
  eliminated_by: null,
  eliminated_at_seq: null,
  eliminated_round: null,
  elimination_cause: null,
  ...extra,
});

function game(count: number, extra: Partial<GameState> = {}): GameState {
  const seats = Array.from({ length: count }, (_, i) => seat(i + 1));
  return {
    ...initialState('game-1'),
    seats,
    order: seats.map((s) => s.seat),
    phase: 'active',
    active_seat: 1,
    first_seat: 1,
    turn: 1,
    round: 1,
    last_seq: 1,
    ...extra,
  };
}

async function open(state: GameState, mySeat: number | null = 1) {
  mountApp('/playgroups/g1/games/game-1/table');
  const socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => {
    socket.readyState = FakeWebSocket.OPEN;
    socket.onopen?.();
  });
  act(() =>
    socket.receive({
      type: 'welcome',
      role: 'host',
      seat: mySeat,
      state,
      last_seq: state.last_seq,
    }),
  );
  return socket;
}

const panels = () => within(screen.getByRole('list', { name: 'Seats' })).getAllByRole('group');

beforeEach(() => {
  FakeWebSocket.instances = [];
  stubWorld({ groups: [group('g1', 'Crew')], players: { g1: [] } });
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe.each([2, 3, 4, 5, 6, 7, 8])('table with %i seats', (count) => {
  it('shows every seat once, in seat order', async () => {
    const state = game(count);
    const order = [...state.order].reverse();
    await open({ ...state, order });
    expect(panels().map((p) => p.getAttribute('aria-label')?.split(', ')[1])).toEqual(
      order.map((id) => NAMES[id - 1]),
    );
  });

  it('places the seats inside the table without overlap', () => {
    const slots = seatSlots(count);
    expect(slots).toHaveLength(count);
    const cells = slots.flatMap(({ column, row }) => {
      expect(column + SEAT_SPAN - 1).toBeLessThanOrEqual(GRID_SIZE);
      expect(row + SEAT_SPAN - 1).toBeLessThanOrEqual(GRID_SIZE);
      return [0, 1].flatMap((x) => [0, 1].map((y) => `${column + x},${row + y}`));
    });
    expect(new Set(cells).size).toBe(cells.length);
  });
});

describe('table layout', () => {
  it('puts two seats facing each other', () => {
    const [a, b] = seatSlots(2);
    expect(a!.column).toBe(b!.column);
    expect([a!.row, b!.row]).toEqual([5, 1]);
  });

  it('only uses the grid from 768px, where the window does not scroll; life is at least 48px', () => {
    const [small, wide] = css.split('@media (width >= 768px)');
    expect(small).not.toContain('display: grid');
    expect(wide).toContain('display: grid');
    expect(wide).toContain('height: 100dvh');
    const rem = /\.seat-life\s*\{\s*font-size:\s*([\d.]+)rem/.exec(css)?.[1];
    expect(Number(rem) * 16).toBeGreaterThanOrEqual(48);
  });
});

describe('seat panel', () => {
  it('shows name, life, commanders with tax, counters, icons and damage received', async () => {
    const state = game(2, {
      monarch: 2,
      initiative: 2,
      commander_damage: { '2': { '1:0': 7, '1:1': 3 } },
    });
    state.seats[0] = seat(1, {
      commanders: [
        { card_id: null, name: 'Atraxa' },
        { card_id: null, name: 'Tymna' },
      ],
      commander_cast: [2, 0],
    });
    state.seats[1] = seat(2, { life: 34, poison: 3, energy: 2, experience: 1 });
    await open(state);
    const [ana, alice] = panels();
    expect(within(ana!).getByText('Atraxa (tax 4)')).toBeInTheDocument();
    expect(within(ana!).getByText('Tymna (tax 0)')).toBeInTheDocument();
    expect(within(ana!).queryByText(/Poison/)).not.toBeInTheDocument();
    expect(within(alice!).getByText('34')).toBeInTheDocument();
    for (const text of [
      'Poison 3',
      'Energy 2',
      'Experience 1',
      'Ana (Atraxa): 7',
      'Ana (Tymna): 3',
    ]) {
      expect(within(alice!).getByText(text)).toBeInTheDocument();
    }
    expect(within(alice!).getByRole('img', { name: 'Monarch' })).toBeInTheDocument();
    expect(within(alice!).getByRole('img', { name: 'Initiative' })).toBeInTheDocument();
  });

  it('marks the active, eliminated and own seats, and names each for screen readers', async () => {
    const state = game(3, { active_seat: 2 });
    state.seats[1] = seat(2, { life: 34 });
    state.seats[2] = seat(3, {
      life: 12,
      poison: 10,
      elimination_reason: 'poison',
      eliminated_at_seq: 1,
    });
    await open(state, 1);
    const [mine, active, out] = panels();
    expect(mine).toHaveAccessibleName('Seat 1, Ana, 40 life, you');
    expect(within(mine!).getByText('You')).toBeInTheDocument();
    expect(active).toHaveAccessibleName('Seat 2, Alice, 34 life, active turn');
    expect(active).toHaveAttribute('data-active', 'true');
    expect(out).toHaveAttribute('data-eliminated', 'true');
    expect(out).toHaveAccessibleName('Seat 3, Bo, 12 life, eliminated: poison');
    expect(
      within(out!)
        .getByText(/Eliminated: poison/)
        .querySelector('svg'),
    ).not.toBeNull();
  });
});

describe('live region', () => {
  const region = () => document.querySelector('[aria-live="polite"][aria-atomic="true"]');

  it('announces committed changes, not the first snapshot', async () => {
    const socket = await open(game(2));
    expect(region()).toHaveTextContent('');
    act(() =>
      socket.receive({
        type: 'event',
        event: {
          v: 1,
          event_id: '00000000-0000-4000-8000-000000000001',
          game_id: 'game-1',
          seq: 2,
          type: 'life_changed',
          payload: { seat: 2, delta: -6 },
          actor: { kind: 'player', player_id: 'p1' },
          on_behalf_of_seat: null,
          ts: '2027-01-01T00:00:00Z',
        },
      }),
    );
    expect(region()).toHaveTextContent('Alice: 34 life');
    expect(panels()[1]).toHaveAccessibleName('Seat 2, Alice, 34 life');
  });
});

describe('phases and connection', () => {
  it('shows the seats in the lobby without an active seat', async () => {
    await open(game(2, { phase: 'lobby', active_seat: null, first_seat: null, turn: 0, round: 0 }));
    expect(screen.getByText('In the lobby. The game has not started.')).toBeInTheDocument();
    expect(panels()).toHaveLength(2);
  });

  it('says when no one is seated', async () => {
    await open(game(0, { phase: 'lobby', active_seat: null, first_seat: null }), null);
    expect(screen.getByText('No one is seated yet.')).toBeInTheDocument();
  });

  it('says when the game does not exist', async () => {
    mountApp('/playgroups/g1/games/game-1/table');
    expect(screen.getByText('Connecting to the game…')).toBeInTheDocument();
    await act(async () => FakeWebSocket.instances.at(-1)!.onclose?.({ code: 4404 }));
    expect(screen.getByText('This game does not exist.')).toBeInTheDocument();
  });
});
