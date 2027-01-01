// S-6.2.5 and S-6.2.6 (web): the live lobby and starting the game, through the real route table
// with a fake socket.
import {
  initialState,
  type ClientMessage,
  type EventPayloads,
  type GameState,
  type Seat,
} from '@mtg-stats/game-core';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mountApp, person, stubWorld, group } from '../test/playgroups-api';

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

function lobby(...seats: Seat[]): GameState {
  return {
    ...initialState('game-1'),
    seats,
    order: seats.map((s) => s.seat),
    last_seq: 3,
  };
}

const two = () => lobby(seat(1, 'Ana'), seat(2, 'Gus'));
const PATH = '/playgroups/g1/games/game-1';

async function open(
  state: GameState,
  { role = 'host', mySeat = 1 }: { role?: 'host' | 'player'; mySeat?: number | null } = {},
) {
  const router = mountApp(PATH);
  await waitFor(() => expect(FakeWebSocket.instances).not.toHaveLength(0));
  const socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => {
    socket.readyState = FakeWebSocket.OPEN;
    socket.onopen?.();
  });
  act(() =>
    socket.receive({ type: 'welcome', role, seat: mySeat, state, last_seq: state.last_seq }),
  );
  return { router, socket };
}

const submitted = (socket: FakeWebSocket) =>
  socket.sent.flatMap((message) => (message.type === 'submit' ? [message.event] : []));

/** The server's broadcast of a stored event. */
function store<T extends keyof EventPayloads>(
  socket: FakeWebSocket,
  seq: number,
  type: T,
  payload: EventPayloads[T],
  eventId: string = crypto.randomUUID(),
) {
  act(() =>
    socket.receive({
      type: 'event',
      event: {
        event_id: eventId,
        game_id: 'game-1',
        seq,
        type,
        payload,
        actor: { kind: 'player', player_id: 'p1' },
        on_behalf_of_seat: null,
        ts: '2026-01-01T00:00:00.000Z',
        v: 1,
      },
    }),
  );
}

const rows = () =>
  within(screen.getByRole('list', { name: 'Seats' }))
    .getAllByRole('listitem')
    .map((row) => row.textContent);

beforeEach(() => {
  FakeWebSocket.instances = [];
  stubWorld({
    groups: [group('g1', 'Crew')],
    players: { g1: [person('p1', 'Ana', 'owner'), person('p2', 'Gus', null)] },
  });
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('roster', () => {
  it('shows name, guest badge, deck or commanders and connection', async () => {
    const state = lobby(
      seat(1, 'Ana', { deck_version_id: 'd1', commanders: [{ card_id: 'c', name: 'Atraxa' }] }),
      seat(2, 'Gus'),
    );
    const { socket } = await open(state);
    act(() =>
      socket.receive({ type: 'presence', connected: [{ player_id: 'p1', role: 'host', seat: 1 }] }),
    );

    await waitFor(() => expect(rows()[1]).toContain('Guest'));
    expect(rows()[0]).toContain('Seat 1: Ana (you) · Commanders: Atraxa · ● Connected');
    expect(rows()[1]).toContain('Seat 2: Gus · Guest · No deck · ○ Not connected');
    expect(rows()[0]).not.toContain('Guest');
  });

  it('adds a player who joins, without a refresh', async () => {
    const { socket } = await open(two());
    store(socket, 4, 'seat_joined', { seat: 3, player_id: 'p3', name: 'Cy' });
    expect(rows()).toHaveLength(3);
    expect(rows()[2]).toContain('Seat 3: Cy');
  });

  it('lets the host remove a seat', async () => {
    const user = userEvent.setup();
    const { socket } = await open(two());
    await user.click(screen.getByRole('button', { name: 'Remove Gus' }));
    expect(submitted(socket)).toMatchObject([{ type: 'seat_left', payload: { seat: 2 } }]);
    expect(rows()).toHaveLength(1);
  });

  it('lets a player leave only their own seat, by keyboard', async () => {
    const user = userEvent.setup();
    const { socket } = await open(two(), { role: 'player', mySeat: 2 });
    expect(screen.queryByRole('button', { name: /Remove/ })).not.toBeInTheDocument();
    screen.getByRole('button', { name: 'Leave' }).focus();
    await user.keyboard('{Enter}');
    expect(submitted(socket)).toMatchObject([{ type: 'seat_left', payload: { seat: 2 } }]);
    store(socket, 4, 'seat_left', { seat: 2 }, submitted(socket)[0]!.event_id);
    expect(screen.getByText("You're no longer at this table.")).toBeInTheDocument();
  });
});

describe('settings', () => {
  it('records the host changes and shows them', async () => {
    const user = userEvent.setup();
    const { socket } = await open(two());
    const life = screen.getByRole('spinbutton', { name: 'Starting life' });
    await user.clear(life);
    await user.type(life, '30');
    await user.click(screen.getByRole('radio', { name: 'Strict' }));
    await user.click(screen.getByRole('button', { name: 'Save settings' }));

    expect(submitted(socket)).toMatchObject([
      { type: 'settings_changed', payload: { starting_life: 30, trust_mode: 'strict' } },
    ]);
    expect(screen.getByText('Starting life: 30')).toBeInTheDocument();
    expect(screen.getByText('Trust mode: Strict')).toBeInTheDocument();
  });

  it('does not send a value out of range', async () => {
    const user = userEvent.setup();
    const { socket } = await open(two());
    const poison = screen.getByRole('spinbutton', { name: 'Poison counters to lose' });
    await user.clear(poison);
    await user.click(screen.getByRole('button', { name: 'Save settings' }));
    expect(poison).toHaveAccessibleDescription('Enter a whole number from 1 to 99.');
    expect(poison).toHaveFocus();
    expect(submitted(socket)).toEqual([]);
  });

  it('is read-only for others, and follows the host', async () => {
    const { socket } = await open(two(), { role: 'player', mySeat: 2 });
    expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start game' })).not.toBeInTheDocument();
    store(socket, 4, 'settings_changed', { starting_life: 25 });
    expect(screen.getByText('Starting life: 25')).toBeInTheDocument();
  });
});

describe('start', () => {
  const openDialog = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByRole('button', { name: 'Start game' }));
    return within(screen.getByRole('dialog', { name: 'Start the game?' }));
  };

  it('needs two players', async () => {
    await open(lobby(seat(1, 'Ana')));
    const button = screen.getByRole('button', { name: 'Start game' });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription('Need at least 2 players');
  });

  it('lists the seats without a deck and starts with the chosen player', async () => {
    const user = userEvent.setup();
    const { router, socket } = await open(two());
    const dialog = await openDialog(user);
    expect(
      within(dialog.getByRole('list', { name: 'Warnings' }))
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['Ana has no deck', 'Gus has no deck']);
    await user.click(dialog.getByRole('radio', { name: 'Gus' }));
    await user.click(dialog.getByRole('button', { name: 'Start' }));

    const [event] = submitted(socket);
    expect(event).toMatchObject({ type: 'game_started', payload: { first_seat: 2 } });
    expect(event!.payload).not.toHaveProperty('random_first_seat');
    // Nothing moves until the server stored it.
    expect(screen.getByText('Starting the game…')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(PATH);

    store(socket, 4, 'game_started', event!.payload as never, event!.event_id);
    expect(router.state.location.pathname).toBe(`${PATH}/table`);
  });

  it('asks the server for a random first player and does not name one', async () => {
    const user = userEvent.setup();
    const { router, socket } = await open(two());
    const dialog = await openDialog(user);
    expect(dialog.getByRole('radio', { name: 'Random' })).toBeChecked();
    await user.click(dialog.getByRole('button', { name: 'Start' }));

    expect(submitted(socket)).toMatchObject([
      { type: 'game_started', payload: { first_seat: 1, random_first_seat: true } },
    ]);
    expect(screen.getByText('Waiting for the host to start the game.')).toBeInTheDocument();
    expect(screen.queryByText(/Turn 1/)).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe(PATH);
  });

  it('moves a waiting player to the table when the host starts', async () => {
    const { router, socket } = await open(two(), { role: 'player', mySeat: 2 });
    store(socket, 4, 'game_started', { first_seat: 2, started_at: '2026-01-01T00:00:00.000Z' });
    expect(router.state.location.pathname).toBe(`${PATH}/table`);
  });

  it('does not move a removed player to the table', async () => {
    const { router, socket } = await open(lobby(seat(1, 'Ana'), seat(2, 'Gus'), seat(3, 'Cy')), {
      role: 'player',
      mySeat: 2,
    });
    store(socket, 4, 'seat_left', { seat: 2 });
    store(socket, 5, 'game_started', { first_seat: 1, started_at: '2026-01-01T00:00:00.000Z' });
    expect(screen.getByText("You're no longer at this table.")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(PATH);
  });

  it('keeps the dialog closed once there are enough players again', async () => {
    const user = userEvent.setup();
    const { socket } = await open(two());
    await openDialog(user);
    store(socket, 4, 'seat_left', { seat: 2 });
    store(socket, 5, 'seat_joined', { seat: 2, player_id: 'p3', name: 'Cy' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('does not pass the choice on to whoever takes the chosen seat', async () => {
    const user = userEvent.setup();
    const { socket } = await open(lobby(seat(1, 'Ana'), seat(2, 'Gus'), seat(3, 'Bo')));
    const dialog = await openDialog(user);
    await user.click(dialog.getByRole('radio', { name: 'Gus' }));
    store(socket, 4, 'seat_left', { seat: 2 });
    store(socket, 5, 'seat_joined', { seat: 2, player_id: 'p4', name: 'Cy' });
    expect(dialog.getByRole('radio', { name: 'Random' })).toBeChecked();
    expect(dialog.getByRole('radio', { name: 'Cy' })).not.toBeChecked();
  });

  it('stays in the lobby of a running game, with a link to the table', async () => {
    const { router } = await open({
      ...two(),
      phase: 'active',
      active_seat: 1,
      first_seat: 1,
      turn: 1,
      round: 1,
    });
    expect(screen.getByRole('link', { name: 'Open the table' })).toHaveAttribute(
      'href',
      `${PATH}/table`,
    );
    expect(router.state.location.pathname).toBe(PATH);
    expect(screen.queryByRole('button', { name: 'Start game' })).not.toBeInTheDocument();
  });
});
