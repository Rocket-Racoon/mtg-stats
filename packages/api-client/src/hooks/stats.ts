import { useInfiniteQuery } from '@tanstack/react-query';
import { useApiClient } from '../client-context';
import type { components } from '../generated/schema';
import { cursorPageOptions } from '../pagination';
import { playgroupScopedKey } from '../query-keys';

export type WinRateRow = components['schemas']['WinRateRowOut'];
export type WinRatePage = components['schemas']['WinRatePage'];
export type WinRateGroup = 'player' | 'deck' | 'commander';
/** The orders the API has: `win_rate` and `games` highest first, `name` A to Z. */
export type WinRateSort = 'win_rate' | 'games' | 'name';

/** `from` and `to` are inclusive end dates, read in the IANA zone `tz`. */
export interface WinRateQuery {
  group_by: WinRateGroup;
  sort: WinRateSort;
  tz: string;
  from?: string;
  to?: string;
}

export const statsKeys = {
  /** `['stats', 'winRates', {...query, playgroupId}]`: the cursor-paged rows. */
  winRates: (playgroupId: string, query: WinRateQuery) =>
    playgroupScopedKey('stats', 'winRates', playgroupId, { ...query }),
};

/** `GET /api/v1/stats/win-rates` (S-7.1.2) for one playgroup. */
export function useWinRates(playgroupId: string, query: WinRateQuery) {
  const client = useApiClient();
  return useInfiniteQuery({
    meta: { errorToast: false }, // shown inline, with Retry
    ...cursorPageOptions({
      queryKey: statsKeys.winRates(playgroupId, query),
      fetchPage: (cursor, signal): Promise<WinRatePage> =>
        client.GET('/api/v1/stats/win-rates', {
          params: {
            query: {
              ...query,
              playgroup_id: playgroupId,
              ...(cursor === null ? {} : { cursor }),
            },
          },
          signal,
        }),
    }),
  });
}
