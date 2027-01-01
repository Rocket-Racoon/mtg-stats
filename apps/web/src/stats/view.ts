import type { WinRateGroup, WinRateQuery, WinRateSort } from '@mtg-stats/api-client';
import { isDate, isUuid } from '../ui/dates';

export const GROUPS = [
  { id: 'player', label: 'Player' },
  { id: 'deck', label: 'Deck' },
  { id: 'commander', label: 'Commander' },
] as const satisfies readonly { id: WinRateGroup; label: string }[];

export const RANGES = [
  { id: 'all', label: 'All time' },
  { id: '30d', label: 'Last 30 days' },
  { id: '90d', label: 'Last 90 days' },
  { id: 'year', label: 'This year' },
  { id: 'custom', label: 'Custom range' },
] as const;
export type Range = (typeof RANGES)[number]['id'];

export const COLUMNS = [
  { id: 'name', label: 'Name' },
  { id: 'games', label: 'Games' },
  { id: 'wins', label: 'Wins' },
  { id: 'draws', label: 'Draws' },
  { id: 'win_rate', label: 'Win rate' },
] as const;
export type Column = (typeof COLUMNS)[number]['id'];

/** The URL parameter that names a playgroup; it is dropped when the active one changes. */
export const PLAYGROUP_PARAMS = ['playgroup'] as const;

export interface View {
  /** From the URL; null means the active playgroup. */
  playgroupId: string | null;
  group: WinRateGroup;
  column: Column;
  range: Range;
  /** The custom range's ends, or ''. */
  from: string;
  to: string;
}

/** What the URL says. A value the page or the API would reject counts as not given. */
export function viewFrom(params: URLSearchParams): View {
  const playgroup = params.get('playgroup');
  const range = RANGES.find((r) => r.id === params.get('range'))?.id ?? 'all';
  const date = (name: string) => {
    const value = params.get(name) ?? '';
    return range === 'custom' && isDate(value) ? value : '';
  };
  return {
    playgroupId: playgroup !== null && isUuid(playgroup) ? playgroup : null,
    group: GROUPS.find((g) => g.id === params.get('by'))?.id ?? 'player',
    column: COLUMNS.find((c) => c.id === params.get('sort'))?.id ?? 'win_rate',
    range,
    from: date('from'),
    to: date('to'),
  };
}

/** The browser's local calendar day as `YYYY-MM-DD`. */
function isoDay(day: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${String(day.getFullYear())}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`;
}

/** The API has no order by wins or draws: those are sorted here, over every row. */
export function serverSort(column: Column): WinRateSort {
  return column === 'wins' || column === 'draws' ? 'win_rate' : column;
}

/** The request for a view. "Last N days" includes today. */
export function queryFrom(view: View, tz: string, today: Date = new Date()): WinRateQuery {
  const query: WinRateQuery = { group_by: view.group, sort: serverSort(view.column), tz };
  const daysAgo = (days: number) =>
    isoDay(new Date(today.getFullYear(), today.getMonth(), today.getDate() - days));
  if (view.range === '30d') query.from = daysAgo(29);
  if (view.range === '90d') query.from = daysAgo(89);
  if (view.range === 'year') query.from = `${String(today.getFullYear())}-01-01`;
  if (view.from) query.from = view.from;
  if (view.to) query.to = view.to;
  return query;
}
