import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useApiClient } from '../client-context';
import type { components } from '../generated/schema';
import { playgroupScopedKey } from '../query-keys';

export type Game = components['schemas']['GameOut'];
export type GameSeat = components['schemas']['GameSeatOut'];
export type TrustMode = Game['trust_mode'];
type GameCreate = components['schemas']['GameCreate'];
type GameJoin = components['schemas']['GameJoin'];
export type JoinedGame = components['schemas']['GameJoinOut'];

export const gameKeys = {
  /** `['games', 'detail', {gameId, playgroupId}]`: one game. */
  detail: (playgroupId: string, gameId: string) =>
    playgroupScopedKey('games', 'detail', playgroupId, { gameId }),
};

/**
 * `POST /api/v1/playgroups/{id}/games` (S-6.2.1): resolves to the new game in the lobby and keeps
 * it in the cache for `useCreatedGame`. A number left out of the body takes the playgroup's
 * default. Errors are shown inline, so the global toast is off.
 */
export function useCreateGame(playgroupId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: (body: GameCreate): Promise<Game> =>
      client.POST('/api/v1/playgroups/{playgroup_id}/games', {
        params: { path: { playgroup_id: playgroupId } },
        body,
      }),
    onSuccess: (game) => {
      const key = gameKeys.detail(playgroupId, game.id);
      // Nothing can fetch it again, so it must not be garbage-collected while unobserved.
      queryClient.setQueryDefaults(key, { gcTime: Infinity });
      queryClient.setQueryData(key, game);
    },
  });
}

/**
 * The game as `useCreateGame` received it, or `undefined` (for example after a reload). The API
 * has no read endpoint for a game yet, so this never fetches.
 */
export function useCreatedGame(playgroupId: string, gameId: string): Game | undefined {
  return useQuery<Game>({ queryKey: gameKeys.detail(playgroupId, gameId), queryFn: skipToken })
    .data;
}

/**
 * `POST /api/v1/games/join` (S-6.2.2). A signed-in user is seated under their own account; without
 * a session, `display_name` creates a guest and the result carries its game-scoped `guest_token`.
 * Errors are shown inline, so the global toast is off.
 */
export function useJoinGame() {
  const client = useApiClient();
  return useMutation({
    meta: { errorToast: false },
    mutationFn: (body: GameJoin): Promise<JoinedGame> =>
      client.POST('/api/v1/games/join', { body }),
  });
}
