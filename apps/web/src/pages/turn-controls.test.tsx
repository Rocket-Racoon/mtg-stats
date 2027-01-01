// S-6.4.6: turn bar, "Pass turn" and "Concede", through the real route table with a fake socket.
import {
  initialState,
  type ClientMessage,
  type GameState,
  type RoomRole,
  type Seat,
} from '@mtg-stats/game-core';
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { group, mountApp, stubWorld } from '../test/playgroups-api';

class FakeWebSocket {
  static readonly OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: ClientMessage[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  constructor(readonly url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(JSON.parse(data) as ClientMessage);
  }

  close() {}

  receive(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

const NOW = Date.parse('2027-01-01T12:00:00.000Z');

const seat = (id: number, name: string, extra: Partial<Seat> = {}): Seat => ({
  seat: id,
  player_id: `p${id}`,
  name,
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

const out: Partial<Seat> = {
  elimination_reason: 'concession',
  eliminated_at_seq: 1,
  eliminated_round: 1,
};

function game(extra: Partial<GameState> = {}): GameState {
  return {
    ...initialState('game-1'),
    seats: [seat(1, 'Ana'), seat(2, 'Alice'), seat(3, 'Bo')],
    order: [1, 2, 3],
    phase: 'active',
    active_seat: 1,
    first_seat: 1,
    turn: 4,
    round: 2,
    started_at: '2027-01-01T11:58:55.000Z',
    last_seq: 1,
    ...extra,
  };
}

let socket: FakeWebSocket;

async function open(state = game(), role: RoomRole = 'player', mySeat: number | null = 1) {
  mountApp('/playgroups/g1/games/game-1/table');
  socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => {
    socket.readyState = FakeWebSocket.OPEN;
    socket.onopen?.();
  });
  act(() =>
    socket.receive({ type: 'welcome', role, seat: mySeat, state, last_seq: state.last_seq }),
  );
}

const remote = (seq: number, type: string, payload: object) =>
  act(() =>
    socket.receive({
      type: 'event',
      event: {
        v: 1,
        event_id: `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`,
        game_id: 'game-1',
        seq,
        type,
        payload,
        actor: { kind: 'player', player_id: 'p2' },
        on_behalf_of_seat: null,
        ts: '2027-01-01T12:00:00.000Z',
      },
    }),
  );

const bar = () => screen.getByRole('region', { name: 'Turn' });
const value = (term: string) => within(bar()).getByText(term).nextElementSibling;
const passButton = () => screen.queryByRole('button', { name: 'Pass turn' });
const panel = (name: string) => screen.getByRole('group', { name: new RegExp(`, ${name},`) });
const submitted = () =>
  socket.sent.flatMap((m) =>
    m.type === 'submit' ? [{ type: m.event.type, payload: m.event.payload }] : [],
  );
const chooseConcede = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Seat menu' }));
  fireEvent.click(screen.getByRole('button', { name: 'Concede' }));
};

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: false });
  vi.setSystemTime(NOW);
  FakeWebSocket.instances = [];
  stubWorld({ groups: [group('g1', 'Crew')], players: { g1: [] } });
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('turn bar', () => {
  it('shows the active player, turn count, individual turn and elapsed time', async () => {
    await open();
    expect(value('Active player')).toHaveTextContent('Ana');
    expect(value('Turn count (rounds)')).toHaveTextContent('2');
    expect(value('Individual turn')).toHaveTextContent('4');
    expect(value('Elapsed')).toHaveTextContent('1:05');
    act(() => vi.advanceTimersByTime(3600_000));
    expect(value('Elapsed')).toHaveTextContent('1:01:05');
  });

  it('is not shown before the game starts', async () => {
    await open(game({ phase: 'lobby', active_seat: null, first_seat: null, started_at: null }));
    expect(screen.queryByRole('region', { name: 'Turn' })).not.toBeInTheDocument();
    expect(passButton()).not.toBeInTheDocument();
  });

  it('follows a pass made on another client', async () => {
    await open(game({ active_seat: 3, turn: 6 }), 'player', 2);
    remote(2, 'turn_passed', {});
    expect(value('Active player')).toHaveTextContent('Ana');
    expect(value('Turn count (rounds)')).toHaveTextContent('3');
    expect(value('Individual turn')).toHaveTextContent('7');
    expect(panel('Ana')).toHaveAttribute('data-active', 'true');
  });
});

describe('pass turn', () => {
  it('records turn_passed and highlights the next surviving seat', async () => {
    const state = game();
    state.seats[1] = seat(2, 'Alice', out);
    await open(state);
    fireEvent.click(passButton()!);
    expect(submitted()).toEqual([{ type: 'turn_passed', payload: {} }]);
    expect(panel('Bo')).toHaveAttribute('data-active', 'true');
    expect(panel('Ana')).toHaveAttribute('data-active', 'false');
    expect(value('Individual turn')).toHaveTextContent('5');
    expect(passButton()).not.toBeInTheDocument();
    expect(bar()).toHaveFocus();
  });

  it('is offered to the host out of turn, and sends one pass until the server answers', async () => {
    await open(game({ active_seat: 2 }), 'host', 1);
    fireEvent.click(passButton()!);
    expect(passButton()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(passButton()!);
    expect(submitted()).toHaveLength(1);
    remote(2, 'turn_passed', {});
    // The stored event is not the one sent here, so the local one is still waiting.
    const [sent] = socket.sent.flatMap((m) => (m.type === 'submit' ? [m.event] : []));
    act(() => socket.receive({ type: 'reject', event_id: sent!.event_id, code: 'forbidden' }));
    expect(passButton()).toHaveAttribute('aria-disabled', 'false');
  });

  it.each([
    ['a player who is not active', 'player' as const, 2],
    ['a spectator', 'spectator' as const, null],
  ])('is not shown to %s', async (_, role, mySeat) => {
    await open(game(), role, mySeat);
    expect(bar()).toBeInTheDocument();
    expect(passButton()).not.toBeInTheDocument();
  });
});

describe('concede', () => {
  it('records player_conceded after the confirmation', async () => {
    await open(game(), 'player', 2);
    chooseConcede();
    expect(submitted()).toEqual([]);
    const dialog = screen.getByRole('dialog', { name: 'Concede the game?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Concede' }));
    expect(submitted()).toEqual([{ type: 'player_conceded', payload: { seat: 2 } }]);
    expect(panel('Alice')).toHaveAttribute('data-eliminated', 'true');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Seat menu' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Game table' })).toHaveFocus();
  });

  it.each(['Cancel button', 'Escape'])('sends nothing when cancelled with %s', async (how) => {
    await open();
    chooseConcede();
    const dialog = screen.getByRole('dialog');
    if (how === 'Escape') fireEvent.keyDown(dialog, { key: 'Escape' });
    else fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    act(() => vi.advanceTimersByTime(10_000));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
    expect(screen.getByRole('button', { name: 'Seat menu' })).toHaveFocus();
  });

  it('is only in the own seat menu, which Escape closes', async () => {
    await open(game(), 'host', 2);
    const toggles = screen.getAllByRole('button', { name: 'Seat menu' });
    expect(toggles).toHaveLength(1);
    expect(panel('Alice')).toContainElement(toggles[0]!);
    fireEvent.click(toggles[0]!);
    expect(toggles[0]).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(screen.getByRole('button', { name: 'Concede' }), { key: 'Escape' });
    expect(toggles[0]).toHaveAttribute('aria-expanded', 'false');
    expect(toggles[0]).toHaveFocus();
  });

  it('is not offered to a spectator or an eliminated seat', async () => {
    const state = game();
    state.seats[0] = seat(1, 'Ana', out);
    await open(state);
    expect(screen.queryByRole('button', { name: 'Seat menu' })).not.toBeInTheDocument();
  });

  it('closes the dialog when the seat is eliminated meanwhile', async () => {
    await open(game(), 'player', 2);
    chooseConcede();
    remote(2, 'player_conceded', { seat: 2 });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
  });
});
