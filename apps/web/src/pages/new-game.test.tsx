// S-6.2.1 (T-6.2.1.3): the "New game" form on the playgroup home and the minimal lobby it opens,
// through the real app with a stubbed API.
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { failure, group, json, mountApp, stubWorld, type Call } from '../test/playgroups-api';

// The lobby's live part has its own tests (game-lobby.test.tsx); here the socket never opens.
class SilentWebSocket {
  static readonly OPEN = 1;
  send() {}
  close() {}
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('WebSocket', SilentWebSocket);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const created = (body: Record<string, unknown>) => ({
  id: 'game-1',
  playgroup_id: 'g1',
  status: 'lobby',
  short_code: 'QX7K2M',
  host_player_id: 'p1',
  starting_life: 40,
  commander_damage_threshold: 21,
  poison_threshold: 10,
  trust_mode: 'casual',
  seats: body.take_seat ? [{ seat: 1, player_id: 'p1', name: 'Ana' }] : [],
  last_seq: 1,
  created_at: '2026-03-01T10:00:00Z',
  ...body,
});

function world(reply?: (call: Call) => Response) {
  return stubWorld({
    groups: [group('g1', 'Crew')],
    players: { g1: [] },
    handler: (call) =>
      call.path === '/api/v1/playgroups/g1/games'
        ? (reply?.(call) ?? json(created(call.body as Record<string, unknown>), 201))
        : undefined,
  });
}

const posted = (calls: Call[]) =>
  calls.filter((c) => c.method === 'POST' && c.path.endsWith('/games')).map((c) => c.body);

const field = (name: string) => screen.findByRole('spinbutton', { name });

describe('new game form', () => {
  it('pre-fills the defaults, explains both trust modes and takes a seat', async () => {
    world();
    mountApp('/playgroups/g1');
    expect(await field('Starting life')).toHaveValue(40);
    expect(await field('Commander damage to lose')).toHaveValue(21);
    expect(await field('Poison counters to lose')).toHaveValue(10);
    expect(screen.getByRole('radio', { name: 'Casual' })).toBeChecked();
    expect(screen.getByRole('radio', { name: 'Casual' })).toHaveAccessibleDescription(
      'Casual: anyone can edit any seat',
    );
    expect(screen.getByRole('radio', { name: 'Strict' })).toHaveAccessibleDescription(
      'Strict: players edit their own seat and the damage they deal; the host edits everything',
    );
    expect(screen.getByRole('checkbox', { name: 'Take a seat' })).toBeChecked();
  });

  it('creates a default game, leaving the numbers to the playgroup, and opens the lobby', async () => {
    const calls = world();
    const user = userEvent.setup();
    const router = mountApp('/playgroups/g1');
    await user.click(await screen.findByRole('button', { name: 'Create game' }));
    expect(await screen.findByRole('heading', { name: 'Game lobby' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/playgroups/g1/games/game-1');
    expect(posted(calls)).toEqual([{ trust_mode: 'casual', take_seat: true }]);
    expect(screen.getByText('QX7K2M')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '/join/QX7K2M' })).toHaveAttribute(
      'href',
      '/join/QX7K2M',
    );
  });

  it('sends the overrides, strict mode and no seat', async () => {
    const calls = world();
    const user = userEvent.setup();
    mountApp('/playgroups/g1');
    const life = await field('Starting life');
    await user.clear(life);
    await user.type(life, '30');
    const poison = await field('Poison counters to lose');
    await user.clear(poison);
    await user.type(poison, '15');
    await user.click(screen.getByRole('radio', { name: 'Strict' }));
    await user.click(screen.getByRole('checkbox', { name: 'Take a seat' }));
    await user.click(screen.getByRole('button', { name: 'Create game' }));
    expect(await screen.findByRole('heading', { name: 'Game lobby' })).toBeInTheDocument();
    expect(posted(calls)).toEqual([
      { starting_life: 30, poison_threshold: 15, trust_mode: 'strict', take_seat: false },
    ]);
  });

  it.each([
    ['Starting life', '0', 999],
    ['Starting life', '1000', 999],
    ['Commander damage to lose', '100', 99],
    ['Poison counters to lose', '', 99],
  ])('rejects %s = "%s" next to the field without a request', async (label, value, max) => {
    const calls = world();
    const user = userEvent.setup();
    mountApp('/playgroups/g1');
    const input = await field(label);
    await user.clear(input);
    if (value) await user.type(input, value);
    await user.click(screen.getByRole('button', { name: 'Create game' }));
    expect(input).toHaveAccessibleDescription(`Enter a whole number from 1 to ${String(max)}.`);
    await waitFor(() => {
      expect(input).toHaveFocus();
    });
    expect(posted(calls)).toEqual([]);
  });

  it('shows an API field error next to the field', async () => {
    world(() =>
      json(
        {
          error: {
            code: 'validation_error',
            message: 'Invalid request.',
            details: { fields: [{ loc: ['body', 'starting_life'], message: 'Too high' }] },
            request_id: 'req-9',
          },
        },
        422,
      ),
    );
    const user = userEvent.setup();
    mountApp('/playgroups/g1');
    await user.click(await screen.findByRole('button', { name: 'Create game' }));
    await waitFor(async () => {
      expect(await field('Starting life')).toHaveAccessibleDescription('Too high');
    });
  });

  it('shows a refusal with its request id and stays on the playgroup', async () => {
    world(() => failure(403, 'forbidden', 'Not allowed.'));
    const user = userEvent.setup();
    const router = mountApp('/playgroups/g1');
    await user.click(await screen.findByRole('button', { name: 'Create game' }));
    expect(await screen.findByText('Not allowed. (request req-9)')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/playgroups/g1');
  });

  it('says so when the lobby is opened without the created game', async () => {
    world();
    mountApp('/playgroups/g1/games/game-9');
    expect(
      await screen.findByText("The join code can't be shown after a reload."),
    ).toBeInTheDocument();
  });
});
