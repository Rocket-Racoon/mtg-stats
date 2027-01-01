// A live game table for tests: the real route table over a fake socket.
import {
  initialState,
  type ClientMessage,
  type GameState,
  type RoomRole,
  type Seat,
} from '@mtg-stats/game-core';
import { act, screen } from '@testing-library/react';
import { vi } from 'vitest';
import { group, mountApp, stubWorld } from './playgroups-api';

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

export const NOW = Date.parse('2027-01-01T12:00:00.000Z');

export const seat = (id: number, name: string, extra: Partial<Seat> = {}): Seat => ({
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

export const out: Partial<Seat> = {
  elimination_reason: 'concession',
  eliminated_at_seq: 1,
  eliminated_round: 1,
};

export function game(extra: Partial<GameState> = {}): GameState {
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

export async function open(state = game(), role: RoomRole = 'player', mySeat: number | null = 1) {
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

export const remote = (seq: number, type: string, payload: object) =>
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

export const panel = (name: string) =>
  screen.getByRole('group', { name: new RegExp(`, ${name},`) });
export const submitted = () =>
  socket.sent.flatMap((m) =>
    m.type === 'submit' ? [{ type: m.event.type, payload: m.event.payload }] : [],
  );
/** The socket of the table opened last. */
export const currentSocket = () => socket;

export function setUpTable() {
  vi.useFakeTimers({ shouldAdvanceTime: false });
  vi.setSystemTime(NOW);
  FakeWebSocket.instances = [];
  stubWorld({ groups: [group('g1', 'Crew')], players: { g1: [] } });
  vi.stubGlobal('WebSocket', FakeWebSocket);
}

export function tearDownTable() {
  vi.useRealTimers();
  vi.unstubAllGlobals();
}
