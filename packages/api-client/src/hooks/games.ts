import {
  keepPreviousData,
  skipToken,
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from '@tanstack/react-query';
import { useApiClient } from '../client-context';
import type { components } from '../generated/schema';
import { playgroupScopedKey, queryKey } from '../query-keys';

export type Game = components['schemas']['GameOut'];
export type GameSeat = components['schemas']['GameSeatOut'];
export type TrustMode = Game['trust_mode'];
type GameCreate = components['schemas']['GameCreate'];
type GameJoin = components['schemas']['GameJoin'];
export type JoinedGame = components['schemas']['GameJoinOut'];
export type GameSummary = components['schemas']['GameSummaryOut'];
export type GameResult = components['schemas']['GameResultOut'];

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

/** Who reads a game: a guest sends their game-scoped token instead of the session's. */
export interface GameReader {
  gameId: string;
  guestToken?: string | undefined;
}

const readerInit = ({ gameId, guestToken }: GameReader) => ({
  params: { path: { game_id: gameId } },
  ...(guestToken ? { headers: { Authorization: `Bearer ${guestToken}` } } : {}),
});

/**
 * `GET /api/v1/games/{id}/summary` (S-6.7.2): the proposed results of a game in `ending`, for the
 * host and seated players. `lastSeq` is the confirmed seq of the live game, so every stored event
 * asks for the summary again; the previous one stays on screen meanwhile.
 */
export function useGameSummary(
  reader: GameReader & { lastSeq: number; enabled: boolean },
): UseQueryResult<GameSummary> {
  const client = useApiClient();
  const { gameId, guestToken, lastSeq, enabled } = reader;
  return useQuery({
    meta: { errorToast: false },
    // The token itself never goes into a key; only which of the two identities reads.
    queryKey: queryKey('games', 'summary', { gameId, lastSeq, guest: guestToken !== undefined }),
    queryFn: enabled
      ? (): Promise<GameSummary> =>
          client.GET('/api/v1/games/{game_id}/summary', readerInit(reader))
      : skipToken,
    placeholderData: keepPreviousData,
  });
}

/** `GET /api/v1/games/{id}/result` (S-6.7.4): the saved results of a finished game. */
export function useGameResult(
  reader: GameReader & { enabled: boolean },
): UseQueryResult<GameResult> {
  const client = useApiClient();
  const { gameId, guestToken, enabled } = reader;
  return useQuery({
    meta: { errorToast: false },
    queryKey: queryKey('games', 'result', { gameId, guest: guestToken !== undefined }),
    queryFn: enabled
      ? (): Promise<GameResult> => client.GET('/api/v1/games/{game_id}/result', readerInit(reader))
      : skipToken,
  });
}
