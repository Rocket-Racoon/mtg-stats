// @vitest-environment jsdom
// S-7.3.2 (web): the history list, its paging and its URL filters, and starting a game from /games.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useActivePlaygroupStore } from '../playgroups/active-store';
import {
  failure,
  group,
  json,
  mountApp,
  person,
  stubWorld,
  type Call,
} from '../test/playgroups-api';

const ANA = '00000000-0000-7000-8000-00000000000a';
const DECK = '00000000-0000-7000-8000-0000000000d1';
const PATH = '/api/v1/games/history';

const seat = (n: number, id: string, name: string, result: string, commander: string) => ({
  seat: n,
  player: { player_id: id, display_name: name, is_guest: false, is_former_member: false },
  deck: n === 1 ? { deck_id: DECK, version_id: 'v1', name: 'Dragons' } : null,
  commanders: [{ card_id: `card-${commander}`, name: commander }],
  placement: result === 'loss' ? 2 : 1,
  result,
});

const game = (id: string, extra: object = {}) => ({
  game_id: id,
  ended_at: '2026-03-05T20:00:00Z',
  date: '2026-03-05',
  duration_seconds: 3600,
  rounds: 9,
  pod_size: 2,
  no_winner: false,
  win_condition: 'combo',
  win_condition_note: '',
  starting_life: 40,
  commander_damage_threshold: 21,
  poison_threshold: 10,
  amended: false,
  seats: [seat(1, ANA, 'Ana', 'win', 'Atraxa'), seat(2, 'b', 'Bruno', 'loss', 'Krenko')],
  ...extra,
});

const day = (value: string) => {
  const [y = 0, m = 1, d = 1] = value.split('-').map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { dateStyle: 'medium' });
};

function setup(
  handler: (call: Call) => Response | undefined = () => undefined,
  path = '/games',
  groups = [group('g1', 'Monday')],
) {
  const calls = stubWorld({
    groups,
    players: { g1: [person(ANA, 'Ana', 'owner')], g2: [] },
    handler: (call) =>
      handler(call) ??
      (call.path === PATH ? json({ items: [game('one')], next_cursor: null }) : undefined),
  });
  const router = mountApp(path);
  return { calls, router };
}

const paged = (call: Call) => {
  if (call.path !== PATH) return undefined;
  return call.query.get('cursor') === 'next'
    ? json({ items: [game('two', { rounds: 4 })], next_cursor: null })
    : json({ items: [game('one')], next_cursor: 'next' });
};

const historyCalls = (calls: Call[]) => calls.filter((call) => call.path === PATH);
const list = () => screen.findByRole('list', { name: 'Past games' });

beforeEach(() => {
  useActivePlaygroupStore.setState({ activeId: null });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('game history', () => {
  it('shows date, winner, commanders, pod size and rounds of each game', async () => {
    const { calls } = setup();
    const games = within(await list());
    expect(games.getByRole('heading')).toHaveTextContent(`${day('2026-03-05')}: Winner: Ana`);
    expect(games.getByText('Players: 2 · Rounds: 9')).toBeInTheDocument();
    expect(games.getByText('Ana: Atraxa')).toBeInTheDocument();
    expect(games.getByText('Bruno: Krenko')).toBeInTheDocument();
    expect(games.queryByText('Amended')).not.toBeInTheDocument();
    const query = historyCalls(calls)[0]!.query;
    expect(query.get('playgroup_id')).toBe('g1');
    expect(query.get('tz')).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });

  it('names the drawn players and marks an amended game', async () => {
    const draw = game('draw', {
      no_winner: true,
      amended: true,
      seats: [seat(1, ANA, 'Ana', 'draw', 'Atraxa'), seat(2, 'b', 'Bruno', 'draw', 'Krenko')],
    });
    setup((call) => (call.path === PATH ? json({ items: [draw], next_cursor: null }) : undefined));
    const games = within(await list());
    expect(games.getByRole('heading')).toHaveTextContent('Draw: Ana, Bruno');
    expect(games.getByText('Amended')).toBeInTheDocument();
  });

  it('loads the next page with the "Load more" button', async () => {
    const { calls } = setup(paged);
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }));
    await screen.findByText('Players: 2 · Rounds: 4');
    expect(screen.getByText('Players: 2 · Rounds: 9')).toBeInTheDocument();
    expect(historyCalls(calls).at(-1)!.query.get('cursor')).toBe('next');
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('loads the next page when the end of the list scrolls into view', async () => {
    let reach: (() => void) | undefined;
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
          reach = () => {
            callback([{ isIntersecting: true }]);
          };
        }
        observe() {}
        disconnect() {}
      },
    );
    setup(paged);
    await screen.findByRole('button', { name: 'Load more' });
    await waitFor(() => {
      expect(reach).toBeDefined();
    });
    act(() => reach!());
    await screen.findByText('Players: 2 · Rounds: 4');
  });

  it('keeps applied filters in the URL and refreshes the list', async () => {
    const { calls, router } = setup();
    await list();
    fireEvent.click(screen.getByRole('button', { name: 'Filters' }));
    const filters = within(screen.getByRole('form', { name: 'Filter games' }));
    const apply = (label: string, value: string) => {
      fireEvent.change(filters.getByLabelText(label), { target: { value } });
    };
    apply('Player', ANA);
    apply('Deck', DECK);
    apply('Commander', 'card-Atraxa');
    apply('From', '2026-01-01');
    apply('To', '2026-03-31');
    const expected = {
      player_id: ANA,
      deck_id: DECK,
      commander: 'card-Atraxa',
      date_from: '2026-01-01',
      date_to: '2026-03-31',
    };
    await waitFor(() => {
      expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual(
        expected,
      );
      expect(Object.fromEntries(historyCalls(calls).at(-1)!.query)).toMatchObject(expected);
    });
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => {
      expect(router.state.location.search).toBe('');
    });
  });

  it('reads the filters from the URL and leaves out values the API would reject', async () => {
    const { calls } = setup(undefined, `/games?player_id=${ANA}&date_from=0002-01-01&deck_id=x`);
    await list();
    const filtered = historyCalls(calls).find((call) => call.query.has('player_id'))!;
    expect(filtered.query.get('player_id')).toBe(ANA);
    expect(filtered.query.has('date_from')).toBe(false);
    expect(filtered.query.has('deck_id')).toBe(false);
  });

  it('lets a date be typed, applying it only once it is complete', async () => {
    const { calls, router } = setup();
    await list();
    fireEvent.click(screen.getByRole('button', { name: 'Filters' }));
    const from = screen.getByLabelText('From');
    // What a browser reports while the segments are typed.
    for (const value of ['0002-03-05', '0020-03-05', '0202-03-05']) {
      fireEvent.change(from, { target: { value } });
      expect(from).toHaveValue(value);
      expect(router.state.location.search).toBe('');
    }
    fireEvent.change(from, { target: { value: '2026-03-05' } });
    await waitFor(() => {
      expect(historyCalls(calls).at(-1)!.query.get('date_from')).toBe('2026-03-05');
    });
    expect(from).toHaveValue('2026-03-05');
    // Editing a segment empties the value for a moment: the filter stays until focus leaves.
    fireEvent.change(from, { target: { value: '' } });
    expect(router.state.location.search).toBe('?date_from=2026-03-05');
    fireEvent.blur(from);
    await waitFor(() => {
      expect(router.state.location.search).toBe('');
    });
  });

  it('keeps a cleared date cleared when another filter changes right after', async () => {
    const { router } = setup(undefined, '/games?date_from=2026-03-05');
    await list();
    const from = screen.getByLabelText('From');
    const player = screen.getByLabelText('Player');
    await screen.findByRole('option', { name: 'Ana' });
    fireEvent.change(from, { target: { value: '' } });
    // One act: no render between the blur and the change.
    act(() => {
      fireEvent.blur(from);
      fireEvent.change(player, { target: { value: ANA } });
    });
    await waitFor(() => {
      expect(router.state.location.search).toBe(`?player_id=${ANA}`);
    });
  });

  it('follows a date changed in the URL', async () => {
    const { router } = setup(undefined, '/games?date_to=2026-01-31');
    await list();
    expect(screen.getByLabelText('To')).toHaveValue('2026-01-31');
    await act(() => router.navigate('/games?date_to=2026-02-28'));
    expect(screen.getByLabelText('To')).toHaveValue('2026-02-28');
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => {
      expect(screen.getByLabelText('To')).toHaveValue('');
    });
  });

  it('keeps a date field empty when filters are cleared after it was focused', async () => {
    const { router } = setup(undefined, '/games?date_to=2026-01-31');
    await list();
    const to = screen.getByLabelText('To');
    fireEvent.focus(to);
    fireEvent.change(to, { target: { value: '2026-02-28' } });
    await waitFor(() => {
      expect(router.state.location.search).toContain('date_to=2026-02-28');
    });
    fireEvent.blur(to);
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => {
      expect(router.state.location.search).toBe('');
    });
    expect(to).toHaveValue('');
  });

  it.each([
    ['date_from', '2026-02-31'],
    ['date_to', '2026-13-01'],
    ['date_from', '2025-02-29'],
    ['commander', '%00'],
    ['commander', 'card%0Ax'],
    ['commander', 'x'.repeat(65)],
    ['player_id', 'nobody'],
  ])('neither sends nor shows a rejected %s=%s', async (name, value) => {
    const { calls } = setup(undefined, `/games?${name}=${value}`);
    await list();
    expect(historyCalls(calls).filter((call) => call.query.has(name))).toEqual([]);
    const filters = within(screen.getByRole('form', { name: 'Filter games' }));
    expect(filters.queryByRole('option', { name: /^Selected/ })).not.toBeInTheDocument();
    for (const label of ['Player', 'Deck', 'Commander', 'From', 'To']) {
      expect(filters.getByLabelText(label)).toHaveValue('');
    }
    expect(filters.getByRole('button', { name: 'Clear filters' })).toBeInTheDocument();
  });

  it('announces the last page and keeps keyboard focus', async () => {
    setup(paged);
    const more = await screen.findByRole('button', { name: 'Load more' });
    more.focus();
    fireEvent.click(more);
    const done = await screen.findByText('All games loaded.');
    await waitFor(() => {
      expect(done).toHaveFocus();
    });
  });

  it('drops the filters when the active playgroup changes', async () => {
    const { router } = setup(undefined, `/games?player_id=${ANA}`, [
      group('g1', 'Monday'),
      group('g2', 'Friday'),
    ]);
    await list();
    act(() => {
      useActivePlaygroupStore.getState().setActive('g2');
    });
    await waitFor(() => {
      expect(router.state.location.search).toBe('');
    });
  });

  it('shows the error with its request id and retries', async () => {
    let fail = true;
    setup((call) =>
      call.path === PATH && fail ? failure(403, 'forbidden', 'Not a member.') : undefined,
    );
    const alert = await screen.findByText(/Not a member\. \(request req-9\)/);
    fail = false;
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    await list();
  });

  it('says so when there are no games', async () => {
    setup((call) => (call.path === PATH ? json({ items: [], next_cursor: null }) : undefined));
    expect(await screen.findByText('No games found.')).toBeInTheDocument();
  });

  it('starts a new game in the active playgroup', async () => {
    const { calls } = setup();
    fireEvent.click(await screen.findByRole('button', { name: 'New game' }));
    fireEvent.click(screen.getByRole('button', { name: 'Create game' }));
    await waitFor(() => {
      expect(calls).toContainEqual(
        expect.objectContaining({ method: 'POST', path: '/api/v1/playgroups/g1/games' }),
      );
    });
  });
});
