import type { TrustMode } from '@mtg-stats/api-client';

/**
 * The numeric settings, with the app's defaults and the API's bounds. No endpoint returns a
 * playgroup's own defaults yet, so a field the user leaves alone is not sent and the server
 * applies the playgroup's.
 */
export const NUMBERS = [
  { name: 'starting_life', label: 'Starting life', initial: '40', max: 999 },
  { name: 'commander_damage_threshold', label: 'Commander damage to lose', initial: '21', max: 99 },
  { name: 'poison_threshold', label: 'Poison counters to lose', initial: '10', max: 99 },
] as const;

export type NumberName = (typeof NUMBERS)[number]['name'];

export const MODES: readonly { value: TrustMode; label: string; help: string }[] = [
  { value: 'casual', label: 'Casual', help: 'Casual: anyone can edit any seat' },
  {
    value: 'strict',
    label: 'Strict',
    help: 'Strict: players edit their own seat and the damage they deal; the host edits everything',
  },
];
