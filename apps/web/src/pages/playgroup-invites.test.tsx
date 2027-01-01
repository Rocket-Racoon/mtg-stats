// S-2.4.2 (T-2.4.2.2): the invite panel on the playgroup home, and the public /invite/<token>
// page for signed-in and signed-out visitors, through the real app with a stubbed API.
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it } from 'vitest';
import { useActivePlaygroupStore } from '../playgroups/active-store';
import { AppRoot } from '../providers/AppRoot';
import { routes } from '../routes';
import { useSessionStore } from '../session/store';
import {
  failure,
  group,
  json,
  mountApp,
  stubWorld,
  type Call,
  type Role,
} from '../test/playgroups-api';

beforeEach(() => {
  localStorage.clear();
});

const LINK = 'https://mtg.example/invite/tok-new'; // secrets-check: allow
const invite = (id: string, status = 'active', use_count = 0) => ({
  id,
  playgroup_id: 'g1',
  status,
  use_count,
  max_uses: 1,
  created_at: '2026-03-01T10:00:00Z',
  expires_at: '2026-03-08T10:00:00Z',
  revoked_at: null,
});

function panelWorld(role: Role, handler?: (call: Call) => Response | undefined) {
  const list = [invite('i1')];
  return stubWorld({
    groups: [group('g1', 'Crew', role)],
    players: { g1: [] },
    handler: (call) => {
      const taken = handler?.(call);
      if (taken) return taken;
      if (call.path === '/api/v1/playgroups/g1/invites') {
        if (call.method === 'GET') return json({ items: list, next_cursor: null });
        list.unshift(invite('i2'));
        return json({ ...invite('i2'), url: LINK }, 201);
      }
      if (call.path === '/api/v1/playgroups/g1/invites/i1/revoke') {
        list.splice(
          list.findIndex((i) => i.id === 'i1'),
          1,
          invite('i1', 'revoked'),
        );
        return json(invite('i1', 'revoked'));
      }
      return undefined;
    },
  });
}

const panel = () => within(screen.getByRole('region', { name: 'Invite people' }));

describe('invite panel', () => {
  it.each<Role>(['owner', 'admin'])(
    'lets the %s create an invite and copy the server link',
    async (role) => {
      const calls = panelWorld(role);
      const user = userEvent.setup();
      mountApp('/playgroups/g1');
      await user.click(await screen.findByRole('button', { name: 'Create invite link' }));
      const field = await panel().findByRole('textbox', { name: 'Invite link' });
      expect(field).toHaveValue(LINK);
      expect(field).toHaveAttribute('readonly');
      expect(panel().getByText(/cannot be shown again/)).toBeInTheDocument();
      expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
        max_uses: 1,
        expires_in_days: 7,
      });
      await user.click(panel().getByRole('button', { name: 'Copy link' }));
      expect(await panel().findByText('Link copied.')).toBeInTheDocument();
      expect(await navigator.clipboard.readText()).toBe(LINK);
    },
  );

  it('does not request or show invites for a plain member', async () => {
    const calls = panelWorld('member');
    mountApp('/playgroups/g1');
    await screen.findByRole('heading', { level: 2, name: 'Crew' });
    expect(screen.queryByRole('button', { name: /invite/i })).not.toBeInTheDocument();
    expect(calls.filter((c) => c.path.endsWith('/invites'))).toHaveLength(0);
  });

  it('lists invites and revokes one after confirmation, by keyboard', async () => {
    const calls = panelWorld('owner');
    const user = userEvent.setup();
    mountApp('/playgroups/g1');
    const button = await screen.findByRole('button', { name: /^Revoke invite created/ });
    expect(panel().getByRole('list', { name: 'Invites' })).toHaveTextContent('Used 0 of 1');
    button.focus();
    await user.keyboard('{Enter}');
    const dialog = await screen.findByRole('dialog', { name: 'Revoke this invite?' });
    expect(calls.filter((c) => c.path.endsWith('/revoke'))).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Revoke invite' }));
    expect(await panel().findByText('Invite revoked.')).toHaveFocus();
    await waitFor(() => {
      expect(panel().getByRole('list', { name: 'Invites' })).toHaveTextContent('Revoked');
    });
    expect(screen.queryByRole('button', { name: /^Revoke invite/ })).not.toBeInTheDocument();
    expect(calls.filter((c) => c.path.endsWith('/revoke'))).toHaveLength(1);
  });

  it('refuses out-of-range values without calling the API', async () => {
    const calls = panelWorld('owner');
    const user = userEvent.setup();
    mountApp('/playgroups/g1');
    const uses = await screen.findByRole('spinbutton', { name: /Number of uses/ });
    await user.clear(uses);
    await user.type(uses, '21');
    await user.click(panel().getByRole('button', { name: 'Create invite link' }));
    expect(uses).toHaveAttribute('aria-invalid', 'true');
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);
  });

  it('shows a create failure with its request id', async () => {
    panelWorld('owner', (call) =>
      call.method === 'POST' ? failure(403, 'forbidden', 'Not allowed.') : undefined,
    );
    const user = userEvent.setup();
    mountApp('/playgroups/g1');
    await user.click(await screen.findByRole('button', { name: 'Create invite link' }));
    expect(await panel().findByRole('alert')).toHaveTextContent('Not allowed. (request req-9)');
  });
});

describe('/invite/<token>', () => {
  const preview = () =>
    json({
      inviter_display_name: 'Ada',
      playgroup_name: 'Crew',
      expires_at: '2030-01-01T00:00:00Z',
    });
  const dead = () => failure(410, 'invite_no_longer_valid');

  function inviteWorld(join: () => Response, shown: () => Response = preview) {
    return stubWorld({
      groups: [],
      players: {},
      handler: (call) => {
        if (call.path === '/api/v1/invites/preview') return shown();
        if (call.path === '/api/v1/invites/join') return join();
        return undefined;
      },
    });
  }
  const joinResult = (already_member: boolean) => () =>
    json({ already_member, playgroup: group('g1', 'Crew') });

  it('joins a signed-in user only after they confirm "Join <P>"', async () => {
    const calls = inviteWorld(joinResult(false));
    const user = userEvent.setup();
    mountApp('/invite/tok-1');
    const button = await screen.findByRole('button', { name: 'Join Crew' });
    expect(screen.queryByLabelText(/password/i)).not.toBeInTheDocument();
    expect(calls.filter((c) => c.path === '/api/v1/invites/join')).toHaveLength(0);
    await user.click(button);
    expect(await screen.findByText('You joined Crew.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Go to Crew' })).toHaveAttribute(
      'href',
      '/playgroups/g1',
    );
    expect(calls.find((c) => c.path === '/api/v1/invites/join')?.body).toEqual({ token: 'tok-1' });
    expect(useActivePlaygroupStore.getState().activeId).toBe('g1');
  });

  it('says "You\'re already in <P>" to a member who confirms', async () => {
    inviteWorld(joinResult(true));
    const user = userEvent.setup();
    mountApp('/invite/tok-1');
    await user.click(await screen.findByRole('button', { name: 'Join Crew' }));
    expect(await screen.findByText("You're already in Crew.")).toBeInTheDocument();
  });

  it('says "already in" to a member who re-opens a used-up link', async () => {
    inviteWorld(joinResult(true), dead);
    mountApp('/invite/tok-1');
    expect(await screen.findByText("You're already in Crew.")).toBeInTheDocument();
  });

  it('shows a dead invite as invalid to a signed-in non-member', async () => {
    inviteWorld(dead, dead);
    mountApp('/invite/tok-1');
    expect(await screen.findByText(/expired or was revoked/)).toHaveAttribute('role', 'alert');
  });

  it('offers a signed-out visitor registration, or signing in and coming back', async () => {
    const calls = inviteWorld(joinResult(false));
    useSessionStore.setState({ status: 'signed_out', accessToken: null });
    const router = createMemoryRouter(routes, { initialEntries: ['/invite/tok-1'] });
    render(<AppRoot router={router} />);
    expect(await screen.findByText('Ada invited you to join Crew.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create account' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Sign in to accept/ })).toHaveAttribute(
      'href',
      '/sign-in?next=%2Finvite%2Ftok-1',
    );
    expect(calls.filter((c) => c.path === '/api/v1/invites/join')).toHaveLength(0);
  });
});
