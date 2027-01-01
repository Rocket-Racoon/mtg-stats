// S-6.2.2 (web): /join and /join/<code> for users and guests, through the real route table.
import { initialState, type ClientMessage, type GameState } from '@mtg-stats/game-core';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter } from 'react-router';
import { RouterProvider } from 'react-router/dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { GUEST_SEATS_ITEM_NAME, useGuestSeats } from '../games/guest-seats';
import { AppProviders } from '../providers/AppProviders';
import { routes } from '../routes';
import { useSessionStore } from '../session/store';

const GAME = '018f0000-0000-7000-8000-000000000001';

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

  close() {
    this.readyState = 3;
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  receive(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

function seat(n: number, name: string): GameState['seats'][number] {
  return {
    seat: n,
    player_id: null,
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
  };
}

const lobby: GameState = {
  ...initialState(GAME),
  seats: [seat(1, 'Host'), seat(2, 'Gus')],
  order: [1, 2],
  last_seq: 2,
};

const joined = {
  game_id: GAME,
  player_id: '018f0000-0000-7000-8000-000000000002',
  seat: 2,
  status: 'lobby',
  last_seq: 2,
  already_seated: false,
  guest_token: null,
  guest_token_expires_at: null,
};
const guestJoined = {
  ...joined,
  guest_token: 'guest-token', // fake fixture value, # secrets-check: allow
  guest_token_expires_at: new Date(Date.now() + 86_400_000).toISOString(),
};

let requests: Request[];

function respond(status: number, body: unknown, headers: Record<string, string> = {}) {
  vi.stubGlobal(
    'fetch',
    vi.fn((input: Request) => {
      requests.push(input.clone());
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json', ...headers },
        }),
      );
    }),
  );
}

function refuse(status: number, code: string, details: unknown = null, headers = {}) {
  respond(status, { error: { code, message: code, details, request_id: 'r1' } }, headers);
}

function mount(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const view = render(
    <AppProviders>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return { router, ...view };
}

const codeField = () => screen.getByRole('textbox', { name: 'Game code' });
const nameField = () => screen.getByRole('textbox', { name: 'Display name' });

async function connect(state: GameState = lobby) {
  // The socket is opened in an effect, which may run after the lobby is first painted.
  await waitFor(() => expect(FakeWebSocket.instances).not.toHaveLength(0));
  const socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => socket.open());
  act(() => socket.receive({ type: 'welcome', role: 'player', seat: 2, state, last_seq: 2 }));
  return socket;
}

async function joinAsGuest(user: ReturnType<typeof userEvent.setup>) {
  await user.type(nameField(), 'Gus');
  await user.click(screen.getByRole('button', { name: 'Join as guest' }));
  await screen.findByRole('heading', { name: 'Game lobby' });
}

beforeEach(() => {
  requests = [];
  FakeWebSocket.instances = [];
  vi.stubGlobal('WebSocket', FakeWebSocket);
  useSessionStore.setState({ status: 'signed_out', accessToken: null });
});

afterEach(() => {
  useGuestSeats.setState({ seats: {} });
  localStorage.removeItem(GUEST_SEATS_ITEM_NAME);
});

describe('guest', () => {
  it('joins with a code and a name, then sees the lobby with the game-scoped token', async () => {
    const user = userEvent.setup();
    respond(200, guestJoined);
    const { router } = mount('/join');

    await user.type(codeField(), ' abc 234 ');
    await joinAsGuest(user);

    expect(await requests[0]!.json()).toEqual({ code: 'ABC234', display_name: 'Gus' });
    expect(requests[0]!.headers.get('Authorization')).toBeNull();
    expect(router.state.location.pathname).toBe('/join/ABC234');

    const socket = await connect();
    expect(socket.url).toContain(`/ws/games/${GAME}`);
    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
    const seats = within(screen.getByRole('list', { name: 'Seats' }));
    expect(seats.getByText('Seat 1: Host')).toBeInTheDocument();
    expect(seats.getByText('Seat 2: Gus (you)')).toBeInTheDocument();
  });

  it('returns to the same seat after a reload without joining again', async () => {
    const user = userEvent.setup();
    respond(200, guestJoined);
    const first = mount('/join/ABC234');
    await joinAsGuest(user);
    first.unmount();

    mount('/join/abc234');
    const socket = await connect();

    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
    expect(requests).toHaveLength(1);
    expect(localStorage.getItem(GUEST_SEATS_ITEM_NAME)).toContain('guest-token');
  });

  it('stops when the token is refused, and offers to join another game', async () => {
    const user = userEvent.setup();
    useGuestSeats.getState().save('ABC234', {
      gameId: GAME,
      token: 'old',
      expiresAt: guestJoined.guest_token_expires_at,
    });
    const { router } = mount('/join/ABC234');
    const socket = await connect();

    await act(async () => socket.receive({ type: 'auth_expired' }));

    expect(screen.getByText('Your access to this game has expired.')).toHaveAttribute(
      'role',
      'status',
    );
    await user.click(screen.getByRole('button', { name: 'Join another game' }));
    expect(router.state.location.pathname).toBe('/join');
    expect(codeField()).toBeInTheDocument();
    expect(useGuestSeats.getState().seats).toEqual({});
  });

  it('asks for a name before sending anything', async () => {
    const user = userEvent.setup();
    mount('/join/ABC234');
    await user.click(screen.getByRole('button', { name: 'Join as guest' }));
    expect(nameField()).toHaveAccessibleDescription('Display name must be 1 to 32 characters.');
    expect(nameField()).toHaveFocus();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('can sign in instead and come back to the code', () => {
    mount('/join/ABC234');
    expect(screen.getByRole('link', { name: /Sign in to join/ })).toHaveAttribute(
      'href',
      '/sign-in?next=%2Fjoin%2FABC234',
    );
  });
});

describe('signed-in user', () => {
  beforeEach(() => {
    useSessionStore.getState().signIn('access-1');
  });

  it('joins under their account, by keyboard, without a name', async () => {
    const user = userEvent.setup();
    respond(200, joined);
    mount('/join/abc234');
    expect(screen.queryByRole('textbox', { name: 'Display name' })).not.toBeInTheDocument();

    await user.type(codeField(), '{Enter}');
    await screen.findByRole('heading', { name: 'Game lobby' });
    const socket = await connect();

    expect(await requests[0]!.json()).toEqual({ code: 'ABC234' });
    expect(requests[0]!.headers.get('Authorization')).toBe('Bearer access-1');
    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'access-1' });
    expect(useGuestSeats.getState().seats).toEqual({});
  });
});

describe('refusals', () => {
  it.each<[number, string, unknown, string]>([
    [404, 'invalid_code', null, 'Code not valid'],
    [409, 'spectate_only', { reason: 'table_full' }, 'This table is full.'],
    [409, 'spectate_only', { reason: 'game_started' }, 'This game has already started.'],
    [409, 'player_name_taken', null, 'That name is already used'],
  ])('%i %s %j says "%s"', async (status, code, details, text) => {
    const user = userEvent.setup();
    refuse(status, code, details);
    mount('/join/ABC234');
    await user.type(nameField(), 'Gus');
    await user.click(screen.getByRole('button', { name: 'Join as guest' }));
    expect(await screen.findByText(text, { exact: false })).toHaveAttribute('role', 'alert');
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it('shows how long to wait when rate limited', async () => {
    const user = userEvent.setup();
    refuse(429, 'rate_limited', null, { 'Retry-After': '30' });
    mount('/join/ABC234');
    await user.type(nameField(), 'Gus');
    await user.click(screen.getByRole('button', { name: 'Join as guest' }));
    expect(await screen.findByText(/too many/i)).toHaveAttribute('role', 'alert');
  });
});

const active: GameState = {
  ...lobby,
  settings: { ...lobby.settings, trust_mode: 'strict' },
  phase: 'active',
  active_seat: 1,
  first_seat: 1,
  turn: 1,
  round: 1,
};

function saveGuestSeat() {
  useGuestSeats.getState().save('ABC234', {
    gameId: GAME,
    token: 'guest-token',
    expiresAt: guestJoined.guest_token_expires_at,
  });
}

/** From the lobby of a running game to the table, whose socket is the second one. */
async function openTable(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('link', { name: 'Open the table' }));
  await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(2));
  return connect(active);
}

/** Strict mode: only the player's own seat can be changed. */
function expectOwnSeatControlsOnly() {
  expect(screen.getByRole('button', { name: 'Add 1 life to Gus' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Add 1 life to Host' })).toBeDisabled();
}

describe('active game', () => {
  it('a signed-out guest opens the table with their token and seat', async () => {
    const user = userEvent.setup();
    saveGuestSeat();
    const { router } = mount('/join/ABC234');
    await connect(active);

    const socket = await openTable(user);

    expect(router.state.location.pathname).toBe(`/games/${GAME}/table`);
    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
    expectOwnSeatControlsOnly();
    expect(screen.getByRole('link', { name: 'Back to the lobby' })).toHaveAttribute(
      'href',
      '/join/ABC234',
    );
  });

  it('a signed-in joiner opens the table with their session', async () => {
    const user = userEvent.setup();
    useSessionStore.getState().signIn('access-1');
    respond(200, { ...joined, status: 'active', already_seated: true });
    const { router } = mount('/join/ABC234');
    await user.click(screen.getByRole('button', { name: 'Join game' }));
    await screen.findByRole('heading', { name: 'Game lobby' });
    await connect(active);

    const socket = await openTable(user);

    expect(router.state.location.pathname).toBe(`/games/${GAME}/table`);
    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'access-1' });
    expectOwnSeatControlsOnly();
  });

  it('sends a signed-out visitor without a seat in the game to sign in', () => {
    const { router } = mount(`/games/${GAME}/table`);
    expect(router.state.location.pathname).toBe('/sign-in');
    expect(FakeWebSocket.instances).toHaveLength(0);
  });
});

describe('guest in the lobby', () => {
  it('moves to the table with their token when the host starts', async () => {
    saveGuestSeat();
    const { router } = mount('/join/ABC234');
    const socket = await connect();

    act(() =>
      socket.receive({
        type: 'event',
        event: {
          event_id: crypto.randomUUID(),
          game_id: GAME,
          seq: 3,
          type: 'game_started',
          payload: { first_seat: 1, started_at: '2026-01-01T00:00:00.000Z' },
          actor: { kind: 'player', player_id: 'host' },
          on_behalf_of_seat: null,
          ts: '2026-01-01T00:00:00.000Z',
          v: 1,
        },
      }),
    );

    expect(router.state.location.pathname).toBe(`/games/${GAME}/table`);
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(2));
    const table = await connect(active);
    expect(table.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
  });

  it('asks before leaving the game', async () => {
    const user = userEvent.setup();
    saveGuestSeat();
    mount('/join/ABC234');
    const socket = await connect();
    const sent = () => socket.sent.filter((message) => message.type === 'submit');

    await user.click(screen.getByRole('button', { name: 'Leave' }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(sent()).toEqual([]);

    await user.click(screen.getByRole('button', { name: 'Leave' }));
    await user.click(screen.getByRole('button', { name: 'Leave game' }));
    expect(sent()).toMatchObject([{ event: { type: 'seat_left', payload: { seat: 2 } } }]);
  });
});

describe('saved guest seat', () => {
  it('opens it from the code form without joining again', async () => {
    const user = userEvent.setup();
    saveGuestSeat();
    const { router } = mount('/join');

    await user.type(codeField(), 'abc234{Enter}');

    expect(router.state.location.pathname).toBe('/join/ABC234');
    const socket = await connect();
    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
    expect(fetch).not.toHaveBeenCalled();
  });

  it('is removed from the device only after confirming', async () => {
    const user = userEvent.setup();
    saveGuestSeat();
    const { router } = mount('/join/ABC234');
    await connect();
    const remove = () =>
      screen.getByRole('button', { name: 'Not you? Remove this seat from this device' });

    await user.click(remove());
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(useGuestSeats.getState().seats).toHaveProperty('ABC234');

    await user.click(remove());
    await user.click(screen.getByRole('button', { name: 'Remove seat' }));
    expect(useGuestSeats.getState().seats).toEqual({});
    expect(router.state.location.pathname).toBe('/join');
    expect(nameField()).toBeInTheDocument();
  });

  it('is offered to a signed-in user, who can continue as the guest', async () => {
    const user = userEvent.setup();
    useSessionStore.getState().signIn('access-1');
    saveGuestSeat();
    mount('/join/ABC234');

    await user.click(screen.getByRole('button', { name: 'Continue as guest' }));

    const socket = await connect();
    expect(socket.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
    expect(fetch).not.toHaveBeenCalled();
  });
});
