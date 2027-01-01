// S-2.3.1 (T-2.3.1.3): add and rename guests from the playgroup home, through the real app.
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import {
  failure,
  group,
  json,
  mountApp,
  person,
  stubWorld,
  type Call,
  type Role,
  type World,
} from '../test/playgroups-api';

beforeEach(() => {
  localStorage.clear();
});

const ME = 'me';
const guestOf = (id: string, name: string, created_by: string) => ({
  ...person(id, name, null),
  created_by,
});
const TAKEN = "A player named 'gus' already exists in this playgroup";

/** A world whose guest routes behave like the API: they change the roster. `ME` is my player id. */
function world(role: Role, take?: (call: Call) => Response | undefined) {
  const roster = [person('p1', 'Olive', 'owner'), guestOf('g-1', 'Gus', 'someone-else')];
  const out: World = {
    groups: [group('g1', 'Crew', role)],
    players: { g1: roster },
    handler: (call) => {
      const taken = take?.(call);
      if (taken) return taken;
      const name = (call.body as { display_name?: string } | null)?.display_name ?? '';
      if (call.method === 'POST' && call.path === '/api/v1/playgroups/g1/guests') {
        roster.push(guestOf('g-new', name, ME));
        return json({ id: 'g-new', display_name: name, created_by: ME }, 201);
      }
      const renamed = /\/guests\/([^/]+)$/.exec(call.path);
      if (call.method === 'PATCH' && renamed) {
        const found = roster.find((p) => p.id === renamed[1]);
        if (found) found.display_name = name;
        return json({ id: renamed[1], display_name: name, created_by: ME });
      }
      return undefined;
    },
  };
  return out;
}

const writes = (calls: Call[]) =>
  calls.filter((c) => c.path.includes('/guests') && c.method !== 'GET');

async function open(role: Role, take?: (call: Call) => Response | undefined) {
  const calls = stubWorld(world(role, take));
  const user = userEvent.setup();
  mountApp('/playgroups/g1');
  await screen.findByText('Gus');
  return { calls, user };
}

async function openAdd(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: 'Add guest' }));
  return screen.getByRole('dialog', { name: 'Add guest' });
}

describe('add guest', () => {
  it.each<Role>(['owner', 'admin', 'member'])(
    'lets a %s add a guest, who appears in the list',
    async (role) => {
      const { calls, user } = await open(role);
      const dialog = await openAdd(user);
      const field = within(dialog).getByRole('textbox', { name: 'Guest name' });
      expect(field).toHaveFocus();
      await user.type(field, '  Hana {Enter}');
      await waitFor(() => {
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      });
      const guests = within(screen.getByRole('region', { name: 'Guests' }));
      expect(await guests.findByText('Hana')).toBeInTheDocument();
      expect(screen.getByText('Added Hana as a guest.')).toBeInTheDocument();
      expect(writes(calls)).toHaveLength(1);
      expect(writes(calls)[0]?.body).toEqual({ display_name: 'Hana' });
      expect(screen.getByRole('button', { name: 'Add guest' })).toHaveFocus();
    },
  );

  it.each(['   ', 'x'.repeat(33)])('rejects the name %j without calling the API', async (name) => {
    const { calls, user } = await open('member');
    const dialog = await openAdd(user);
    await user.type(within(dialog).getByRole('textbox'), name);
    await user.click(within(dialog).getByRole('button', { name: 'Add' }));
    expect(within(dialog).getByRole('alert')).toHaveTextContent('1 to 32 characters');
    expect(writes(calls)).toHaveLength(0);
  });

  it('accepts 32 characters', async () => {
    const { calls, user } = await open('member');
    const dialog = await openAdd(user);
    await user.type(within(dialog).getByRole('textbox'), `${'x'.repeat(32)}{Enter}`);
    await waitFor(() => {
      expect(writes(calls)).toHaveLength(1);
    });
  });

  it('shows a taken name next to the field and keeps the dialog open', async () => {
    const { user } = await open('member', (call) =>
      call.method === 'POST' && call.path.endsWith('/guests')
        ? failure(409, 'player_name_taken', TAKEN)
        : undefined,
    );
    const dialog = await openAdd(user);
    const field = within(dialog).getByRole('textbox');
    await user.type(field, 'gus{Enter}');
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(TAKEN);
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveFocus();
    await user.type(field, 'x');
    expect(within(dialog).queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows any other failure with its request id', async () => {
    const { user } = await open('member', (call) =>
      call.method === 'POST' && call.path.endsWith('/guests')
        ? failure(500, 'internal_error', 'Broken.')
        : undefined,
    );
    const dialog = await openAdd(user);
    await user.type(within(dialog).getByRole('textbox'), 'Hana{Enter}');
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Broken. (request req-9)');
  });

  it('closes on Escape without adding anything', async () => {
    const { calls, user } = await open('member');
    await openAdd(user);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(writes(calls)).toHaveLength(0);
  });
});

describe('rename guest', () => {
  it.each<Role>(['owner', 'admin'])('lets the %s rename any guest', async (role) => {
    const { calls, user } = await open(role);
    await user.click(screen.getByRole('button', { name: 'Rename Gus' }));
    const dialog = screen.getByRole('dialog', { name: 'Rename Gus' });
    const field = within(dialog).getByRole('textbox');
    expect(field).toHaveValue('Gus');
    await user.clear(field);
    await user.type(field, 'Augustus');
    await user.click(within(dialog).getByRole('button', { name: 'Save name' }));
    expect(await screen.findByRole('button', { name: 'Rename Augustus' })).toBeInTheDocument();
    expect(writes(calls)[0]).toMatchObject({
      method: 'PATCH',
      path: '/api/v1/playgroups/g1/guests/g-1',
      body: { display_name: 'Augustus' },
    });
  });

  it('is offered to a member for a guest they created, never for someone else’s', async () => {
    const { user } = await open('member');
    expect(screen.queryByRole('button', { name: /^Rename/ })).not.toBeInTheDocument();
    const dialog = await openAdd(user);
    await user.type(within(dialog).getByRole('textbox'), 'Hana{Enter}');
    expect(await screen.findByRole('button', { name: 'Rename Hana' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Rename Gus' })).not.toBeInTheDocument();
  });

  it('is offered to a member for a guest they created earlier, as after a reload', async () => {
    const w = world('member');
    w.players['g1']?.push(guestOf('g-2', 'Ivy', ME));
    stubWorld(w);
    mountApp('/playgroups/g1');
    expect(await screen.findByRole('button', { name: 'Rename Ivy' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Rename Gus' })).not.toBeInTheDocument();
  });

  it('is never offered for members', async () => {
    await open('owner');
    expect(screen.queryByRole('button', { name: 'Rename Olive' })).not.toBeInTheDocument();
  });

  it('shows the 403 when the API refuses', async () => {
    const { user } = await open('admin', (call) =>
      call.method === 'PATCH' ? failure(403, 'forbidden', 'Not allowed.') : undefined,
    );
    await user.click(screen.getByRole('button', { name: 'Rename Gus' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Save name' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Not allowed.');
  });
});
