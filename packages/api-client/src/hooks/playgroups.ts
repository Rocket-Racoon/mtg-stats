import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useApiClient } from '../client-context';
import { ApiError } from '../errors';
import type { components } from '../generated/schema';
import { cursorPageOptions } from '../pagination';
import { playgroupScopedKey, queryKey } from '../query-keys';

type PlaygroupCreate = components['schemas']['PlaygroupCreate'];
type InviteCreate = components['schemas']['InviteCreate'];
export type Invite = components['schemas']['InviteOut'];
export type InvitePage = components['schemas']['InvitePageOut'];
export type InviteCreated = components['schemas']['InviteCreated'];
export type Playgroup = components['schemas']['PlaygroupOut'];
export type PlaygroupPage = components['schemas']['PlaygroupPageOut'];
export type PlaygroupRole = Playgroup['role'];
export type PlaygroupPlayer = components['schemas']['PlaygroupPlayerOut'];
export type PlaygroupPlayerPage = components['schemas']['PlaygroupPlayerPageOut'];
export type InviteJoinResult = components['schemas']['InviteJoinOut'];
export type Guest = components['schemas']['GuestOut'];

/** The API's largest page: fewer round trips for a roster that is read whole. */
const ROSTER_PAGE_SIZE = 200;

export const playgroupKeys = {
  /** `['playgroups', 'list', {}]`: the caller's playgroups. */
  list: () => queryKey('playgroups', 'list'),
  /** `['playgroups', 'detail', {playgroupId}]`: one playgroup with the caller's role. */
  detail: (playgroupId: string) => playgroupScopedKey('playgroups', 'detail', playgroupId),
  /** `['playgroups', 'players', {playgroupId}]`: the roster (members, then guests). */
  players: (playgroupId: string) => playgroupScopedKey('playgroups', 'players', playgroupId),
  /** `['playgroups', 'invites', {playgroupId}]`: the playgroup's invites, newest first. */
  invites: (playgroupId: string) => playgroupScopedKey('playgroups', 'invites', playgroupId),
  /** `['playgroups', 'deadInviteMembership', {token}]`: see `useDeadInviteMembership`. */
  deadInviteMembership: (token: string) =>
    queryKey('playgroups', 'deadInviteMembership', { token }),
};

/** `GET /api/v1/playgroups`: every playgroup the caller belongs to, with their role, by cursor. */
export function usePlaygroups() {
  const client = useApiClient();
  return useInfiniteQuery(
    cursorPageOptions({
      queryKey: playgroupKeys.list(),
      fetchPage: (cursor, signal): Promise<PlaygroupPage> =>
        client.GET('/api/v1/playgroups', {
          params: { query: cursor === null ? {} : { cursor } },
          signal,
        }),
    }),
  );
}

/**
 * `POST /api/v1/playgroups` (S-2.4.1): resolves to the new playgroup (201, caller is the owner)
 * and invalidates the list. A 422 `validation_error` carries field errors in `details`; the form
 * shows those inline and toasts other failures itself, so the global toast is off.
 */
export function useCreatePlaygroup() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: (body: PlaygroupCreate): Promise<Playgroup> =>
      client.POST('/api/v1/playgroups', { body }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: playgroupKeys.list() }),
  });
}

/**
 * `GET /api/v1/playgroups/{id}`: one playgroup with the caller's role. A non-member or an unknown
 * id is a 404 `not_found` (no retry). The key carries the id, so a switch never shows old data.
 */
export function usePlaygroup(playgroupId: string, options: { enabled?: boolean } = {}) {
  const client = useApiClient();
  return useQuery({
    enabled: options.enabled ?? true,
    queryKey: playgroupKeys.detail(playgroupId),
    queryFn: ({ signal }): Promise<Playgroup> =>
      client.GET('/api/v1/playgroups/{playgroup_id}', {
        params: { path: { playgroup_id: playgroupId } },
        signal,
      }),
  });
}

/**
 * `GET /api/v1/playgroups/{id}/players` (S-2.2.4), by cursor: active members first (each group in
 * alphabetical order), then guests. Callers that need the whole roster follow `next_cursor`
 * until `hasNextPage` is false.
 */
export function usePlaygroupPlayers(playgroupId: string) {
  const client = useApiClient();
  return useInfiniteQuery(
    cursorPageOptions({
      queryKey: playgroupKeys.players(playgroupId),
      fetchPage: (cursor, signal): Promise<PlaygroupPlayerPage> =>
        client.GET('/api/v1/playgroups/{playgroup_id}/players', {
          params: {
            path: { playgroup_id: playgroupId },
            query:
              cursor === null ? { limit: ROSTER_PAGE_SIZE } : { limit: ROSTER_PAGE_SIZE, cursor },
          },
          signal,
        }),
    }),
  );
}

/**
 * `POST /api/v1/playgroups/{id}/guests` (S-2.3.1): any member adds a guest (201) and the roster is
 * refetched. A name already used in the playgroup is a 409 `player_name_taken`. Errors are shown
 * inline, so the global toast is off.
 */
export function useAddGuest(playgroupId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: (displayName: string): Promise<Guest> =>
      client.POST('/api/v1/playgroups/{playgroup_id}/guests', {
        params: { path: { playgroup_id: playgroupId } },
        body: { display_name: displayName },
      }),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: playgroupKeys.players(playgroupId) }),
  });
}

/**
 * `PATCH /api/v1/playgroups/{id}/guests/{player_id}` (S-2.3.1): the guest's creator, the owner or
 * an admin (anyone else: 403 `forbidden`). The roster is refetched even after a failure (the
 * guest may be gone), and a 403 also refetches the caller's role. Errors are shown inline.
 */
export function useRenameGuest(playgroupId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: ({
      playerId,
      displayName,
    }: {
      playerId: string;
      displayName: string;
    }): Promise<Guest> =>
      client.PATCH('/api/v1/playgroups/{playgroup_id}/guests/{player_id}', {
        params: { path: { playgroup_id: playgroupId, player_id: playerId } },
        body: { display_name: displayName },
      }),
    onSettled: (_data, error) =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: playgroupKeys.players(playgroupId) }),
        error instanceof ApiError && error.code === 'forbidden'
          ? queryClient.invalidateQueries({ queryKey: playgroupKeys.detail(playgroupId) })
          : null,
      ]),
  });
}

/**
 * `POST /api/v1/invites/join`: the signed-in caller joins with an invite token (the token goes in
 * the body, never a URL). Resolves to `{already_member, playgroup}` and invalidates the list. A
 * revoked, expired, used-up or unknown token is a 410 `invite_no_longer_valid`. Errors are shown
 * inline, so the global toast is off.
 */
export function useJoinWithInvite() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: (token: string): Promise<InviteJoinResult> =>
      client.POST('/api/v1/invites/join', { body: { token } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: playgroupKeys.list() }),
  });
}

/** `GET /api/v1/playgroups/{id}/invites`: owner or admin only, by cursor. Never carries tokens. */
export function usePlaygroupInvites(playgroupId: string) {
  const client = useApiClient();
  return useInfiniteQuery(
    cursorPageOptions({
      queryKey: playgroupKeys.invites(playgroupId),
      fetchPage: (cursor, signal): Promise<InvitePage> =>
        client.GET('/api/v1/playgroups/{playgroup_id}/invites', {
          params: {
            path: { playgroup_id: playgroupId },
            query: cursor === null ? {} : { cursor },
          },
          signal,
        }),
    }),
  );
}

/**
 * `POST /api/v1/playgroups/{id}/invites`: resolves to the new invite with its one-time `url`
 * (the server builds it; only a hash of the token is kept). The result is not cached once unused
 * (`gcTime: 0`). Errors are shown inline, so the global toast is off.
 */
export function useCreatePlaygroupInvite(playgroupId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    gcTime: 0,
    meta: { errorToast: false },
    mutationFn: (body: InviteCreate): Promise<InviteCreated> =>
      client.POST('/api/v1/playgroups/{playgroup_id}/invites', {
        params: { path: { playgroup_id: playgroupId } },
        body,
      }),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: playgroupKeys.invites(playgroupId) }),
  });
}

/** `POST /api/v1/playgroups/{id}/invites/{invite_id}/revoke`: idempotent, owner or admin only. */
export function useRevokePlaygroupInvite(playgroupId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: (inviteId: string): Promise<Invite> =>
      client.POST('/api/v1/playgroups/{playgroup_id}/invites/{invite_id}/revoke', {
        params: { path: { playgroup_id: playgroupId, invite_id: inviteId } },
      }),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: playgroupKeys.invites(playgroupId) }),
  });
}

/**
 * For a signed-in visitor whose invite preview answered 410: `POST /api/v1/invites/join` answers
 * `already_member: true` to a member of the invite's playgroup whatever the invite's state, and
 * a dead invite never creates a membership, so asking is safe. Anyone else gets the 410 again.
 * Use it only once the preview has said the invite is dead.
 */
export function useDeadInviteMembership(token: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: playgroupKeys.deadInviteMembership(token),
    enabled: token !== '',
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
    queryFn: (): Promise<InviteJoinResult> =>
      client.POST('/api/v1/invites/join', { body: { token } }),
  });
}
