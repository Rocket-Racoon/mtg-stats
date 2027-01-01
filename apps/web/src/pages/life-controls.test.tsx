// S-6.4.3: life controls with batched deltas, through the real route table with a fake socket.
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

const seat = (id: number, name: string): Seat => ({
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
});

function game(trust: 'casual' | 'strict' = 'casual'): GameState {
  const base = initialState('game-1');
  return {
    ...base,
    settings: { ...base.settings, trust_mode: trust },
    seats: [seat(1, 'Ana'), seat(2, 'Alice')],
    order: [1, 2],
    phase: 'active',
    active_seat: 1,
    first_seat: 1,
    turn: 1,
    round: 1,
    last_seq: 1,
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

const panel = (name: string) => screen.getByRole('group', { name: new RegExp(`, ${name},`) });
const plus = (name = 'Alice') => screen.getByRole('button', { name: `Add 1 life to ${name}` });
const minus = (name = 'Alice') =>
  screen.getByRole('button', { name: `Remove 1 life from ${name}` });
const badge = (name = 'Alice') => within(panel(name)).getByRole('status');
const life = (name = 'Alice') => panel(name).querySelector('.seat-life');
const submitted = () => socket.sent.flatMap((m) => (m.type === 'submit' ? [m.event.payload] : []));
const wait = (ms: number) => act(() => vi.advanceTimersByTime(ms));
const click = (button: HTMLElement) => {
  fireEvent.pointerDown(button, { button: 0 });
  fireEvent.pointerUp(button, { button: 0 });
  fireEvent.click(button, { detail: 1 });
};
const key = (name: string, k: string, shiftKey = false) =>
  fireEvent.keyDown(panel(name), { key: k, shiftKey });

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: false });
  FakeWebSocket.instances = [];
  stubWorld({ groups: [group('g1', 'Crew')], players: { g1: [] } });
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('clicking', () => {
  it('commits five clicks as one change of 5 after 1.5 s', async () => {
    await open();
    for (let i = 0; i < 5; i += 1) {
      click(plus());
      wait(200);
    }
    expect(badge()).toHaveTextContent('+5');
    expect(life()).toHaveTextContent('40');
    wait(1299);
    expect(submitted()).toEqual([]);
    wait(1);
    expect(submitted()).toEqual([{ seat: 2, delta: 5 }]);
    expect(life()).toHaveTextContent('45');
    expect(badge()).toBeEmptyDOMElement();
  });

  it('applies 10 after 500 ms of holding, then every 600 ms, in one batch', async () => {
    await open();
    click(minus());
    wait(1400);
    fireEvent.pointerDown(minus(), { button: 0 });
    wait(499);
    expect(badge()).toHaveTextContent('−1');
    wait(1);
    expect(badge()).toHaveTextContent('−11');
    wait(600);
    expect(badge()).toHaveTextContent('−21');
    fireEvent.pointerUp(minus(), { button: 0 });
    fireEvent.click(minus(), { detail: 1 });
    expect(badge()).toHaveTextContent('−21');
    wait(1500);
    expect(submitted()).toEqual([{ seat: 2, delta: -21 }]);
  });

  it('sends nothing when discarded with the badge button or Escape', async () => {
    await open();
    click(plus());
    fireEvent.click(screen.getByRole('button', { name: 'Discard +1 life for Alice' }));
    click(plus());
    fireEvent.keyDown(document.body, { key: 'Escape' });
    wait(5000);
    expect(badge()).toBeEmptyDOMElement();
    expect(submitted()).toEqual([]);
  });

  it('sends nothing for a net change of zero', async () => {
    await open();
    click(plus());
    click(minus());
    wait(5000);
    expect(submitted()).toEqual([]);
  });
});

describe('a pending batch', () => {
  it('is sent once when the page is left before it commits', async () => {
    await open();
    click(plus());
    wait(500);
    await act(async () => {
      fireEvent.click(screen.getByRole('link', { name: 'Back to the lobby' }));
    });
    wait(5000);
    expect(screen.queryByRole('list', { name: 'Seats' })).not.toBeInTheDocument();
    expect(submitted()).toEqual([{ seat: 2, delta: 1 }]);
  });

  it('survives a remote event', async () => {
    await open();
    click(plus());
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
          actor: { kind: 'player', player_id: 'p2' },
          on_behalf_of_seat: null,
          ts: '2027-01-01T00:00:00Z',
        },
      }),
    );
    expect(life()).toHaveTextContent('34');
    expect(badge()).toHaveTextContent('+1');
    wait(1500);
    expect(submitted()).toEqual([{ seat: 2, delta: 1 }]);
    expect(life()).toHaveTextContent('35');
  });
});

describe('keyboard', () => {
  it('commits right away on Enter, with Shift for 10', async () => {
    await open();
    expect(panel('Alice')).toHaveAttribute('tabindex', '0');
    key('Alice', '+', true);
    key('Alice', '-');
    expect(badge()).toHaveTextContent('+9');
    key('Alice', 'Enter');
    expect(submitted()).toEqual([{ seat: 2, delta: 9 }]);
    key('Alice', '_', true);
    key('Alice', 'Enter');
    expect(submitted()).toEqual([
      { seat: 2, delta: 9 },
      { seat: 2, delta: -10 },
    ]);
  });
});

describe('layouts where Shift and "+" give "*"', () => {
  it('adds 10, but not for the 8 key or the numpad multiply key', async () => {
    await open();
    const star = (code: string) =>
      fireEvent.keyDown(panel('Alice'), { key: '*', code, shiftKey: true });
    star('Digit8');
    star('NumpadMultiply');
    expect(badge()).toBeEmptyDOMElement();
    star('BracketRight');
    expect(badge()).toHaveTextContent('+10');
  });
});

describe('permissions', () => {
  it('enables every seat for a seated player in a casual game', async () => {
    await open(game('casual'));
    for (const button of [plus('Ana'), minus('Ana'), plus(), minus()]) {
      expect(button).toBeEnabled();
    }
  });

  it('disables other seats in a strict game, keys included', async () => {
    await open(game('strict'));
    expect(plus('Ana')).toBeEnabled();
    expect(plus()).toBeDisabled();
    expect(minus()).toBeDisabled();
    key('Alice', '+');
    wait(5000);
    expect(submitted()).toEqual([]);
  });

  it('enables every seat for the host of a strict game, and none for a spectator', async () => {
    await open(game('strict'), 'host');
    expect(plus()).toBeEnabled();
    act(() =>
      socket.receive({
        type: 'welcome',
        role: 'spectator',
        seat: null,
        state: game(),
        last_seq: 1,
      }),
    );
    expect(plus()).toBeDisabled();
  });

  it('says when the server rejects the change', async () => {
    await open();
    click(plus());
    wait(1500);
    const sent = socket.sent.find((m) => m.type === 'submit')!;
    act(() => socket.receive({ type: 'reject', event_id: sent.event.event_id, code: 'forbidden' }));
    expect(screen.getByText('A change was not accepted.')).toBeInTheDocument();
    expect(life()).toHaveTextContent('40');
  });
});
