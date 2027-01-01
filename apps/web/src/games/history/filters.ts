import type { GameHistoryFilters } from '@mtg-stats/api-client';

/** The filters kept in the URL; the names are the API's query parameters. */
export const FILTER_NAMES = ['player_id', 'deck_id', 'commander', 'date_from', 'date_to'] as const;
export type FilterName = (typeof FILTER_NAMES)[number];

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A real calendar day in the API's range. A half-typed year (0002) falls outside it. */
export function isDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value < '1970-01-01' || value > '9998-12-31') {
    return false;
  }
  // Round trip: 2026-02-31 parses as a March day (or not at all).
  const day = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(day.getTime()) && day.toISOString().startsWith(value);
}

/** What the API rejects in `commander`: control characters and lone surrogates. */
const CONTROL = /[\p{Cc}\p{Cs}]/u;

const VALID: Record<FilterName, (value: string) => boolean> = {
  player_id: (value) => UUID.test(value),
  deck_id: (value) => UUID.test(value),
  commander: (value) => value !== '' && [...value].length <= 64 && !CONTROL.test(value),
  date_from: isDate,
  date_to: isDate,
};

/** The browser's IANA zone, or UTC when it has none the server would know. */
export function browserTimeZone(): string {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return zone && zone !== 'Etc/Unknown' ? zone : 'UTC';
}

/** The request's filters. A hand-edited URL value the API would reject is left out. */
export function filtersFrom(params: URLSearchParams, tz: string): GameHistoryFilters {
  const filters: GameHistoryFilters = { tz };
  for (const name of FILTER_NAMES) {
    const value = params.get(name);
    if (value !== null && VALID[name](value)) filters[name] = value;
  }
  return filters;
}
