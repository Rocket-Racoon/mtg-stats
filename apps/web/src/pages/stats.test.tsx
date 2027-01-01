// @vitest-environment jsdom
// S-7.1.4 (web): the win-rate tabs, filters kept in the URL, sorting, paging and the empty state.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useActivePlaygroupStore } from '../playgroups/active-store';
import { queryFrom, viewFrom } from '../stats/view';
import { failure, group, json, mountApp, stubWorld, type Call } from '../test/playgroups-api';

const G1 = '00000000-0000-7000-8000-0000000000a1';
const G2 = '00000000-0000-7000-8000-0000000000a2';
const PATH = '/api/v1/stats/win-rates';

const row = (name: string, extra: object = {}) => ({
  id: name,
  name,
  games: 11,
  wins: 3,
  draws: 1,
  win_rate: 3 / 11,
  player_id: name,
  deck_id: null,
  commanders: [],
  is_guest: false,
  is_former_member: false,
  ...extra,
});

const page = (items: object[], next_cursor: string | null = null) =>
  json({ items, next_cursor, time_zone: 'UTC' });

function setup(handler: (call: Call) => Response | undefined = () => undefined, path = '/stats') {
  const calls = stubWorld({
    groups: [group(G1, 'Monday'), group(G2, 'Friday')],
    players: {},
    handler: (call) => handler(call) ?? (call.path === PATH ? page([row('Ana')]) : undefined),
  });
  const router = mountApp(path);
  return { calls, router };
}

const paged = (call: Call) => {
  if (call.path !== PATH) return undefined;
  return call.query.get('cursor') === 'next'
    ? page([row('Bruno', { wins: 9 })])
    : page([row('Ana')], 'next');
};

const statsCalls = (calls: Call[]) => calls.filter((call) => call.path === PATH);
const lastQuery = (calls: Call[]) => Object.fromEntries(statsCalls(calls).at(-1)!.query);
const search = (router: ReturnType<typeof mountApp>) =>
  Object.fromEntries(new URLSearchParams(router.state.location.search));
const names = () => screen.getAllByRole('rowheader').map((cell) => cell.textContent);
const choose = (label: string, value: string) => {
  const filters = within(screen.getByRole('form', { name: 'Filter stats' }));
  fireEvent.change(filters.getByLabelText(label), { target: { value } });
};
const loaded = () => screen.findAllByRole('rowheader');

beforeEach(() => {
  useActivePlaygroupStore.setState({ activeId: null });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('stats page', () => {
  it('shows the Player tab with name, games, wins, draws and win rate', async () => {
    const { calls } = setup();
    const cells = within((await screen.findByRole('rowheader', { name: 'Ana' })).closest('tr')!);
    expect(cells.getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      '11 games',
      '3',
      '1',
      new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 }).format(
        3 / 11,
      ),
    ]);
    expect(screen.getByRole('tab', { name: 'Player' })).toHaveAttribute('aria-selected', 'true');
    expect(lastQuery(calls)).toEqual({
      group_by: 'player',
      playgroup_id: G1,
      sort: 'win_rate',
      tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });
  });

  it('labels guests and former members', async () => {
    setup((call) =>
      call.path === PATH
        ? page([row('Gus', { is_guest: true }), row('Xia', { is_former_member: true })])
        : undefined,
    );
    await loaded();
    expect(names()).toEqual(['GusGuest', 'XiaFormer member']);
  });

  it('switches to the Deck and Commander tabs, by click and arrow keys', async () => {
    const { calls, router } = setup();
    await loaded();
    fireEvent.click(screen.getByRole('tab', { name: 'Deck' }));
    await waitFor(() => {
      expect(lastQuery(calls).group_by).toBe('deck');
    });
    expect(search(router)).toEqual({ by: 'deck' });
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Deck' }), { key: 'ArrowRight' });
    await waitFor(() => {
      expect(lastQuery(calls).group_by).toBe('commander');
    });
    expect(screen.getByRole('tab', { name: 'Commander' })).toHaveFocus();
  });

  it('keeps the playgroup and date preset in the URL and refreshes', async () => {
    const { calls, router } = setup();
    await loaded();
    await screen.findByRole('option', { name: 'Friday' });
    choose('Playgroup', G2);
    choose('Date range', '30d');
    await waitFor(() => {
      expect(lastQuery(calls)).toMatchObject({ playgroup_id: G2 });
      expect(lastQuery(calls).from).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    });
    expect(search(router)).toEqual({ playgroup: G2, range: '30d' });
  });

  it('restores the same view from the URL', async () => {
    const { calls } = setup(
      undefined,
      `/stats?playgroup=${G2}&range=custom&from=2026-03-01&to=2026-03-31&by=deck&sort=games`,
    );
    await loaded();
    expect(lastQuery(calls)).toMatchObject({
      playgroup_id: G2,
      group_by: 'deck',
      sort: 'games',
      from: '2026-03-01',
      to: '2026-03-31',
    });
    expect(screen.getByLabelText('From')).toHaveValue('2026-03-01');
    await waitFor(() => {
      const filters = within(screen.getByRole('form', { name: 'Filter stats' }));
      expect(filters.getByLabelText('Playgroup')).toHaveValue(G2);
    });
  });

  it('applies a typed custom date only once it is complete', async () => {
    const { calls, router } = setup(undefined, '/stats?range=custom');
    await loaded();
    const from = screen.getByLabelText('From');
    fireEvent.change(from, { target: { value: '0002-03-05' } });
    expect(from).toHaveValue('0002-03-05');
    expect(search(router)).toEqual({ range: 'custom' });
    fireEvent.change(from, { target: { value: '2026-03-05' } });
    await waitFor(() => {
      expect(lastQuery(calls).from).toBe('2026-03-05');
    });
  });

  it.each([
    ['a tab', () => screen.getByRole('tab', { name: 'Deck' }), { by: 'deck' }],
    ['a header', () => screen.getByRole('button', { name: 'Name' }), { sort: 'name' }],
  ])('keeps a cleared date cleared when %s is tapped right after', async (_, target, added) => {
    const { router } = setup(undefined, '/stats?range=custom&from=2026-03-05');
    await loaded();
    const from = screen.getByLabelText('From');
    fireEvent.change(from, { target: { value: '' } });
    const tapped = target();
    // One act: no render between the blur and the click, as with a touch.
    act(() => {
      fireEvent.blur(from);
      fireEvent.click(tapped);
    });
    await waitFor(() => {
      expect(search(router)).toEqual({ range: 'custom', ...added });
    });
  });

  it('sorts by draws over every page', async () => {
    setup((call) => {
      if (call.path !== PATH) return undefined;
      return call.query.get('cursor') === 'next'
        ? page([row('Bruno', { draws: 4 })])
        : page([row('Ana')], 'next');
    });
    await loaded();
    fireEvent.click(screen.getByRole('button', { name: 'Draws' }));
    await waitFor(() => {
      expect(names()).toEqual(['Bruno', 'Ana']);
    });
  });

  it('keeps the rows when a later page fails, and retries it without losing focus', async () => {
    let fail = true;
    setup((call) =>
      call.query.get('cursor') === 'next' && fail
        ? failure(403, 'forbidden', 'Not a member.')
        : paged(call),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }));
    const alert = await screen.findByText(/Not a member\./);
    expect(names()).toEqual(['Ana']);
    fail = false;
    const retry = within(alert).getByRole('button', { name: 'Retry' });
    retry.focus();
    fireEvent.click(retry);
    await screen.findByRole('rowheader', { name: 'Bruno' });
    await waitFor(() => {
      expect(document.activeElement).not.toBe(document.body);
    });
  });

  it('never sends values the API would reject', async () => {
    const { calls } = setup(
      undefined,
      '/stats?playgroup=x&range=custom&from=2026-02-31&to=nope&by=card&sort=luck',
    );
    await loaded();
    for (const call of statsCalls(calls)) {
      expect(Object.fromEntries(call.query)).toMatchObject({
        playgroup_id: G1,
        group_by: 'player',
        sort: 'win_rate',
      });
      expect(call.query.has('from') || call.query.has('to')).toBe(false);
    }
  });

  it('drops the playgroup filter when the active playgroup changes', async () => {
    const { router } = setup(undefined, `/stats?playgroup=${G1}`);
    await screen.findByRole('option', { name: 'Friday' });
    await loaded();
    act(() => {
      useActivePlaygroupStore.getState().setActive(G2);
    });
    await waitFor(() => {
      expect(router.state.location.search).toBe('');
    });
  });

  it('sorts by a column header with the keyboard', async () => {
    const user = userEvent.setup();
    const { calls, router } = setup();
    await loaded();
    const header = screen.getByRole('button', { name: 'Name' });
    while (document.activeElement !== header) await user.tab();
    await user.keyboard('{Enter}');
    await waitFor(() => {
      expect(lastQuery(calls).sort).toBe('name');
    });
    expect(search(router)).toEqual({ sort: 'name' });
    expect(screen.getByRole('columnheader', { name: 'Name' })).toHaveAttribute(
      'aria-sort',
      'ascending',
    );
    expect(screen.getByRole('button', { name: 'Name' })).toHaveFocus();
  });

  it('sorts by wins over every page', async () => {
    const { calls } = setup(paged);
    await screen.findByRole('button', { name: 'Load more' });
    fireEvent.click(screen.getByRole('button', { name: 'Wins' }));
    await waitFor(() => {
      expect(names()).toEqual(['Bruno', 'Ana']);
    });
    expect(statsCalls(calls).every((call) => call.query.get('sort') === 'win_rate')).toBe(true);
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('appends the next page with "Load more"', async () => {
    const { calls } = setup(paged);
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }));
    await screen.findByRole('rowheader', { name: 'Bruno' });
    expect(names()).toEqual(['Ana', 'Bruno']);
    expect(lastQuery(calls).cursor).toBe('next');
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('explains that no games match', async () => {
    setup((call) => (call.path === PATH ? page([]) : undefined));
    expect(await screen.findByText(/No games match these filters/)).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('shows the error with its request id and retries', async () => {
    let fail = true;
    setup((call) =>
      call.path === PATH && fail ? failure(403, 'forbidden', 'Not a member.') : undefined,
    );
    const alert = await screen.findByText(/Not a member\. \(request req-9\)/);
    fail = false;
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    await screen.findByRole('rowheader', { name: 'Ana' });
  });
});

describe('date presets', () => {
  const today = new Date(2026, 2, 5);
  const from = (range: string) =>
    queryFrom(viewFrom(new URLSearchParams({ range })), 'UTC', today).from;

  it('counts today in the last 30 and 90 days, and starts the year on 1 January', () => {
    expect(from('30d')).toBe('2026-02-04');
    expect(from('90d')).toBe('2025-12-06');
    expect(from('year')).toBe('2026-01-01');
    expect(from('all')).toBeUndefined();
  });
});
