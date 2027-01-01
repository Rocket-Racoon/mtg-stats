import type { LocalEvent } from '@mtg-stats/game-core';
import { create } from 'zustand';

export type DamageKind = 'commander' | 'damage' | 'drain';

export const KIND_LABEL: Record<DamageKind, string> = {
  commander: 'Commander damage',
  damage: 'Damage',
  drain: 'Drain',
};

/** The largest amount of a `commander_damage`, and of a life change (CONTRACT.md 4.5, 4.6). */
export const MAX_AMOUNT = 999;

export interface Damage {
  kind: DamageKind;
  source: number;
  /** Index of the source's commander; only for `commander`. */
  commander: number;
  target: number;
  amount: number;
}

export function damageEvent({ kind, source, commander, target, amount }: Damage): LocalEvent {
  if (kind === 'commander') {
    return {
      type: 'commander_damage',
      payload: { source_seat: source, commander, target_seat: target, amount },
    };
  }
  if (kind === 'drain') {
    return { type: 'drain', payload: { source_seat: source, target_seat: target, amount } };
  }
  return { type: 'life_changed', payload: { seat: target, delta: -amount, source_seat: source } };
}

/** What the amount is remembered by: one commander, or the seat for damage and drain. */
export function sourceKey(gameId: string, d: Pick<Damage, 'kind' | 'source' | 'commander'>) {
  return d.kind === 'commander' ? `${gameId}|${d.source}:${d.commander}` : `${gameId}|${d.source}`;
}

/** The last amount dealt by each source, for the stepper's starting value. Not persisted. */
export const useLastAmounts = create<{ amounts: Record<string, number> }>()(() => ({
  amounts: {},
}));

export function rememberAmount(key: string, amount: number) {
  useLastAmounts.setState((s) => ({ amounts: { ...s.amounts, [key]: amount } }));
}
