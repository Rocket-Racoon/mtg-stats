import type { EliminationReason, GameState, Seat } from '@mtg-stats/game-core';

export const REASON_LABEL: Record<EliminationReason, string> = {
  life: 'life total',
  commander_damage: 'commander damage',
  poison: 'poison',
  concession: 'conceded',
  declared: 'declared out',
};

/** The seats in seat order (`state.order`), which is where people sit around the table. */
export function seatsInOrder(state: GameState): Seat[] {
  return state.order.flatMap((id) => state.seats.find((s) => s.seat === id) ?? []);
}

export function seatName(seat: Seat): string {
  return seat.name || `Seat ${seat.seat}`;
}

export function commanderName(seat: Seat, index: number): string {
  const name = seat.commanders[index]?.name;
  if (name) return name;
  return seat.commanders.length > 1 ? `Commander ${index + 1}` : 'Commander';
}

export interface DamageEntry {
  /** `"<source seat>:<commander index>"`, as in the game state. */
  key: string;
  from: string;
  amount: number;
}

/** The commander damage `seat` has taken, per source commander. */
export function damageReceived(state: GameState, seat: number): DamageEntry[] {
  return Object.entries(state.commander_damage[String(seat)] ?? {})
    .filter(([, amount]) => amount !== 0)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, amount]) => {
      const [sourceId, index] = key.split(':').map(Number) as [number, number];
      const source = state.seats.find((s) => s.seat === sourceId);
      const from = source
        ? `${seatName(source)} (${commanderName(source, index)})`
        : `Seat ${sourceId}`;
      return { key, from, amount };
    });
}

export function isActiveSeat(state: GameState, seat: Seat): boolean {
  const running = state.phase === 'active' || state.phase === 'ending';
  return running && state.active_seat === seat.seat;
}

/** What a screen reader calls a seat, e.g. "Seat 2, Alice, 34 life, active turn". */
export function seatLabel(state: GameState, seat: Seat, isMine: boolean): string {
  const parts = [`Seat ${seat.seat}`, seatName(seat), `${seat.life} life`];
  if (isActiveSeat(state, seat)) parts.push('active turn');
  if (isMine) parts.push('you');
  if (seat.elimination_reason) {
    parts.push(`eliminated: ${REASON_LABEL[seat.elimination_reason]}`);
  }
  return parts.join(', ');
}
