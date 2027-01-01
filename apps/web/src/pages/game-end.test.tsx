// S-6.7.1 (ending banner, "End game") and S-6.7.3 (review and confirm, final screen), through the
// real route table with a fake socket and a stubbed API.
import { initialState, type GameState, type Seat } from '@mtg-stats/game-core';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useGuestSeats } from '../games/guest-seats';
import { failure, group, json, mountApp, stubWorld } from '../test/playgroups-api';

interface Sent {
  type: string;
  event?: { event_id: string; type: string; payload: Record<string, unknown> };
}

class FakeWebSocket {
  static readonly OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: Sent[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  constructor(readonly url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(JSON.parse(data) as Sent);
  }
  close() {}

  receive(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

const NAMES = ['Ana', 'Bo', 'Cy', 'Di'];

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

const out = (seq: number): Partial<Seat> => ({
  elimination_reason: 'life',
  eliminated_at_seq: seq,
  life: 0,
});

function game(extra: Partial<GameState> = {}, seats?: Seat[]): GameState {
  const all = seats ?? [1, 2, 3, 4].map((id) => seat(id));
  return {
    ...initialState('game-1'),
    seats: all,
    order: all.map((s) => s.seat),
    phase: 'active',
    active_seat: 1,
    first_seat: 1,
    turn: 5,
    round: 2,
    last_seq: 10,
    ...extra,
  };
}

const ending = () =>
  game({ phase: 'ending', winner_seat: 1 }, [
    seat(1),
    seat(2, out(9)),
    seat(3, out(8)),
    seat(4, out(7)),
  ]);

const summarySeat = (id: number, placement: number, result: 'win' | 'loss' | 'draw') => ({
  seat: id,
  player_id: `p${id}`,
  name: NAMES[id - 1]!,
  placement,
  result,
  elimination_reason: null,
  eliminated_by: null,
  eliminated_round: null,
});

const SUMMARY = {
  no_winner: false,
  winner_seat: 1,
  win_condition: 'combat_damage',
  win_condition_note: '',
  round_count: 7,
  turn_count: 28,
  duration_seconds: 600,
  settings: {
    starting_life: 40,
    commander_damage_threshold: 21,
    poison_threshold: 10,
    trust_mode: 'casual',
  },
  seats: [
    summarySeat(1, 1, 'win'),
    summarySeat(2, 2, 'loss'),
    summarySeat(3, 3, 'loss'),
    summarySeat(4, 4, 'loss'),
  ],
};

let summary: typeof SUMMARY;
let failSummary: boolean;
let calls: ReturnType<typeof stubWorld>;

async function open(state: GameState, role = 'host', path = '/playgroups/g1/games/game-1/table') {
  mountApp(path);
  const socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => {
    socket.readyState = FakeWebSocket.OPEN;
    socket.onopen?.();
  });
  act(() => socket.receive({ type: 'welcome', role, seat: 1, state, last_seq: state.last_seq }));
  return socket;
}

const submissions = (socket: FakeWebSocket) =>
  socket.sent.filter((m) => m.type === 'submit').map((m) => m.event!);

function store(socket: FakeWebSocket, type: string, payload: unknown, seq = 11) {
  const submitted = submissions(socket)
    .filter((e) => e.type === type)
    .at(-1);
  act(() =>
    socket.receive({
      type: 'event',
      event: {
        v: 1,
        event_id: submitted?.event_id ?? '00000000-0000-4000-8000-000000000009',
        game_id: 'game-1',
        seq,
        type,
        payload,
        actor: { kind: 'player', player_id: 'p1' },
        on_behalf_of_seat: null,
        ts: '2027-01-01T00:00:00.000Z',
      },
    }),
  );
}

const review = () => screen.findByRole('form', { name: 'Review results' });
const placementTexts = () =>
  within(screen.getByRole('list', { name: 'Placements' }))
    .getAllByRole('listitem')
    .map((li) => li.querySelector('.placement-name')!.textContent);
const confirm = () => screen.getByRole('button', { name: 'Confirm' });

beforeEach(() => {
  FakeWebSocket.instances = [];
  summary = structuredClone(SUMMARY);
  failSummary = false;
  calls = stubWorld({
    groups: [group('g1', 'Crew')],
    players: { g1: [] },
    handler: (call) => {
      if (call.path === '/api/v1/games/game-1/summary') {
        return failSummary ? failure(404, 'not_found') : json(summary);
      }
      if (call.path === '/api/v1/games/game-1/result') {
        return json({
          game_id: 'game-1',
          playgroup_id: 'g1',
          ended_at: '2027-01-01T00:00:00Z',
          round_count: 8,
          duration_seconds: 600,
          no_winner: false,
          win_condition: 'combo',
          win_condition_note: '',
          seats: SUMMARY.seats,
        });
      }
      return undefined;
    },
  });
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  useGuestSeats.setState({ seats: {} });
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('end of the game (S-6.7.1)', () => {
  it('tells the host to review when the game reaches ending', async () => {
    const socket = await open(
      game({}, [seat(1), seat(2), seat(3, out(8)), seat(4, out(7))]),
      'host',
    );
    expect(screen.queryByText('Game over — review results')).not.toBeInTheDocument();
    store(socket, 'player_conceded', { seat: 2 });
    expect(screen.getByText('Game over — review results')).toBeInTheDocument();
    expect(await review()).toBeInTheDocument();
  });

  it('tells everyone else to wait, with a read-only copy', async () => {
    await open(ending(), 'player');
    expect(screen.getByText('Waiting for host to confirm')).toBeInTheDocument();
    expect(await screen.findByText('Winner: Ana')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });

  it('does not ask for the summary as a spectator', async () => {
    await open(ending(), 'spectator');
    expect(screen.getByText('Waiting for host to confirm')).toBeInTheDocument();
    expect(calls.some((c) => c.path.endsWith('/summary'))).toBe(false);
  });

  it('updates the read-only copy when another event is stored', async () => {
    const socket = await open(ending(), 'player');
    await screen.findByText('Rounds: 7');
    summary.round_count = 9;
    store(socket, 'life_changed', { seat: 1, delta: -1 });
    expect(await screen.findByText('Rounds: 9')).toBeInTheDocument();
  });

  it('keeps the table usable while ending', async () => {
    await open(ending());
    await review();
    await userEvent.click(screen.getByRole('button', { name: 'Show the table' }));
    expect(screen.getByRole('list', { name: 'Seats' })).toBeVisible();
  });

  it('offers "End game" to the host only', async () => {
    await open(game(), 'player');
    expect(screen.queryByRole('button', { name: 'End game' })).not.toBeInTheDocument();
  });

  it('sends a winner with a D5 win condition, never "draw"', async () => {
    const user = userEvent.setup();
    const socket = await open(game({}, [seat(1), seat(2), seat(3, out(8))]));
    await user.click(screen.getByRole('button', { name: 'End game' }));
    const dialog = within(screen.getByRole('dialog'));
    const winner = dialog.getByRole('combobox', { name: 'Winner' });
    expect(within(winner).queryByRole('option', { name: 'Cy' })).not.toBeInTheDocument();
    const condition = dialog.getByRole('combobox', { name: 'Win condition' });
    expect(within(condition).queryByRole('option', { name: /draw/i })).not.toBeInTheDocument();
    const send = dialog.getByRole('button', { name: 'End game' });
    await user.selectOptions(winner, 'Bo');
    await user.selectOptions(condition, 'Other');
    expect(send).toHaveAttribute('aria-disabled', 'true');
    await user.type(dialog.getByRole('textbox', { name: 'Note (required)' }), 'Lab Maniac');
    await user.click(send);
    expect(submissions(socket)).toMatchObject([
      {
        type: 'game_end_requested',
        payload: { winner_seat: 2, win_condition: 'other', win_condition_note: 'Lab Maniac' },
      },
    ]);
  });

  it('sends "No winner (draw)" without a winner or condition', async () => {
    const user = userEvent.setup();
    const socket = await open(game());
    await user.click(screen.getByRole('button', { name: 'End game' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('checkbox', { name: 'No winner (draw)' }));
    expect(dialog.queryByRole('combobox')).not.toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'End game' }));
    expect(submissions(socket)[0]!.payload).toEqual({ no_winner: true });
  });
});

describe('host review (S-6.7.3)', () => {
  it('is pre-filled, marks edited fields and confirms the final summary', async () => {
    const user = userEvent.setup();
    const socket = await open(ending());
    await review();
    expect(placementTexts()).toEqual(['1. Ana', '2. Bo', '3. Cy', '4. Di']);
    expect(screen.queryByText('edited')).not.toBeInTheDocument();
    await user.selectOptions(screen.getByRole('combobox', { name: 'Winner' }), 'Bo');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Win condition' }), 'Combo');
    const rounds = screen.getByRole('spinbutton', { name: 'Turn count (rounds)' });
    await user.clear(rounds);
    await user.type(rounds, '8');
    // Winner, condition, rounds and the two swapped placements.
    expect(screen.getAllByText('edited')).toHaveLength(5);
    await user.click(confirm());
    const payload = {
      summary: {
        no_winner: false,
        win_condition: 'combo',
        win_condition_note: '',
        round_count: 8,
        seats: [
          { seat: 2, placement: 1, result: 'win' },
          { seat: 1, placement: 2, result: 'loss' },
          { seat: 3, placement: 3, result: 'loss' },
          { seat: 4, placement: 4, result: 'loss' },
        ],
      },
    };
    expect(submissions(socket)).toMatchObject([{ type: 'game_ended', payload }]);
    expect(screen.getByRole('button', { name: 'Saving…' })).toBeInTheDocument();
    store(socket, 'game_ended', payload);
    expect(await screen.findByText('Win condition: Combo')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Final results' })).toBeInTheDocument();
  });

  it('sends nothing on Enter in the rounds or note field', async () => {
    const user = userEvent.setup();
    const socket = await open(ending());
    await review();
    await user.type(screen.getByRole('spinbutton', { name: 'Turn count (rounds)' }), '{Enter}');
    await user.type(screen.getByRole('textbox', { name: 'Note (optional)' }), '{Enter}');
    expect(confirm()).toHaveAttribute('type', 'button');
    expect(submissions(socket)).toEqual([]);
  });

  it('names the largest number of rounds', async () => {
    const user = userEvent.setup();
    await open(ending());
    await review();
    const rounds = screen.getByRole('spinbutton', { name: 'Turn count (rounds)' });
    await user.clear(rounds);
    await user.type(rounds, '2147483648');
    expect(
      screen.getByText('Rounds must be a whole number from 1 to 2147483647.'),
    ).toBeInTheDocument();
  });

  it('keeps the summary and the edits when a refetch fails', async () => {
    const user = userEvent.setup();
    const socket = await open(ending());
    await review();
    await user.selectOptions(screen.getByRole('combobox', { name: 'Win condition' }), 'Combo');
    failSummary = true;
    store(socket, 'life_changed', { seat: 1, delta: -1 });
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Win condition' })).toHaveValue('combo');
  });

  it('renumbers with move buttons and ties, using competition ranking', async () => {
    const user = userEvent.setup();
    await open(ending());
    await review();
    await user.click(screen.getByRole('button', { name: 'Tie with the player above: Di' }));
    expect(placementTexts()).toEqual(['1. Ana', '2. Bo', '3. Cy', '3. Di']);
    const up = screen.getByRole('button', { name: 'Move up: Cy' });
    up.focus();
    await user.keyboard('{Enter}');
    expect(placementTexts()).toEqual(['1. Ana', '2. Cy', '3. Bo', '3. Di']);
    expect(screen.getByRole('button', { name: 'Move up: Cy' })).toHaveFocus();
    await user.click(screen.getByRole('button', { name: 'Move down: Cy' }));
    expect(placementTexts()).toEqual(['1. Ana', '2. Bo', '3. Cy', '3. Di']);
  });

  it('reorders by dragging with the keyboard', async () => {
    // jsdom has no layout: give each row a position from its place in the list.
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: Element,
    ) {
      const li = this.closest('li');
      const index = li ? [...li.parentElement!.children].indexOf(li) : 0;
      return new DOMRect(0, index * 50, 300, 40);
    });
    const user = userEvent.setup();
    await open(ending());
    await review();
    screen.getByRole('button', { name: 'Drag Bo' }).focus();
    for (const key of [' ', '{ArrowUp}', ' ']) {
      await user.keyboard(key);
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    }
    await waitFor(() => expect(placementTexts()).toEqual(['1. Bo', '2. Ana', '3. Cy', '4. Di']));
  });

  it.each([
    [
      'two players placed 1st',
      async () =>
        userEvent.click(screen.getByRole('button', { name: 'Tie with the player above: Bo' })),
      'With a winner, only one player can be placed 1st.',
    ],
    [
      '"Other" with no note',
      async () =>
        userEvent.selectOptions(screen.getByRole('combobox', { name: 'Win condition' }), 'Other'),
      '"Other" needs a note describing the win condition.',
    ],
    [
      'a draw with one player 1st',
      async () => userEvent.click(screen.getByRole('checkbox', { name: 'No winner (draw)' })),
      'A draw needs two or more players sharing 1st place.',
    ],
  ])('disables Confirm and explains %s', async (_name, edit, message) => {
    const socket = await open(ending());
    await review();
    await edit();
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(confirm()).toHaveAttribute('aria-disabled', 'true');
    await userEvent.click(confirm());
    expect(submissions(socket)).toEqual([]);
  });

  it('clears the win condition for a draw', async () => {
    const user = userEvent.setup();
    const socket = await open(ending());
    await review();
    await user.click(screen.getByRole('checkbox', { name: 'No winner (draw)' }));
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Tie with the player above: Bo' }));
    await user.click(confirm());
    expect(submissions(socket)[0]!.payload).toMatchObject({
      summary: {
        no_winner: true,
        win_condition: null,
        seats: [
          { seat: 1, placement: 1, result: 'draw' },
          { seat: 2, placement: 1, result: 'draw' },
          { seat: 3, placement: 3, result: 'loss' },
          { seat: 4, placement: 4, result: 'loss' },
        ],
      },
    });
  });
});

describe('final screen', () => {
  it('shows the saved result of a finished game', async () => {
    await open(game({ phase: 'finished', winner_seat: 1, active_seat: null }), 'spectator');
    expect(await screen.findByText('Winner: Ana')).toBeInTheDocument();
    expect(screen.getByText('Rounds: 8')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'End game' })).not.toBeInTheDocument();
  });

  it("reads with a guest's game token", async () => {
    useGuestSeats.setState({
      seats: {
        ABC: { gameId: 'game-1', token: 'guest-token', expiresAt: '2999-01-01T00:00:00Z' },
      },
    });
    const fetch = vi.mocked(globalThis.fetch);
    await open(
      game({ phase: 'finished', winner_seat: 1, active_seat: null }),
      'player',
      '/games/game-1/table?as=guest',
    );
    await screen.findByText('Winner: Ana');
    const request = fetch.mock.calls
      .map(([input]) => input as Request)
      .find((r) => r.url.endsWith('/result'))!;
    expect(request.headers.get('Authorization')).toBe('Bearer guest-token');
  });
});
