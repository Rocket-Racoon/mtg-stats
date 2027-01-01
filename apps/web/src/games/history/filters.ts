import type { GameHistoryFilters } from '@mtg-stats/api-client';
import { isDate, isUuid } from '../../ui/dates';

/** The filters kept in the URL; the names are the API's query parameters. */
export const FILTER_NAMES = ['player_id', 'deck_id', 'commander', 'date_from', 'date_to'] as const;
export type FilterName = (typeof FILTER_NAMES)[number];

/** What the API rejects in `commander`: control characters and lone surrogates. */
const CONTROL = /[\p{Cc}\p{Cs}]/u;

const VALID: Record<FilterName, (value: string) => boolean> = {
  player_id: (value) => isUuid(value),
  deck_id: (value) => isUuid(value),
  commander: (value) => value !== '' && [...value].length <= 64 && !CONTROL.test(value),
  date_from: isDate,
  date_to: isDate,
};

/** The request's filters. A hand-edited URL value the API would reject is left out. */
export function filtersFrom(params: URLSearchParams, tz: string): GameHistoryFilters {
  const filters: GameHistoryFilters = { tz };
  for (const name of FILTER_NAMES) {
    const value = params.get(name);
    if (value !== null && VALID[name](value)) filters[name] = value;
  }
  return filters;
}
