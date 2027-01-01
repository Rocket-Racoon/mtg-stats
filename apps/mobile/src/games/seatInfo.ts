import type { EliminationReason, GameState, Seat } from '@mtg-stats/game-core';

export const REASON_LABEL: Record<EliminationReason, string> = {
  life: 'life total',
  commander_damage: 'commander damage',
  poison: 'poison',
  concession: 'conceded',
  declared: 'declared out',
};

export function seatName(seat: Seat): string {
  return seat.name || `Seat ${seat.seat}`;
}

export function commanderName(seat: Seat, index: number): string {
  const name = seat.commanders[index]?.name;
  if (name) return name;
  return seat.commanders.length > 1 ? `Commander ${index + 1}` : 'Commander';
}

/** The seats in seat order (`state.order`), which is where people sit around the table. */
export function seatsInOrder(state: GameState): Seat[] {
  return state.order.flatMap((id) => state.seats.find((s) => s.seat === id) ?? []);
}

export interface DamageEntry {
  /** `"<source seat>:<commander index>"`, as in the game state. */
  key: string;
  sourceSeat: number;
  commander: string;
  from: string;
  amount: number;
}

/** The commander damage `seat` has taken, per source commander. */
export function damageReceived(state: GameState, seat: number): DamageEntry[] {
  return Object.entries(state.commander_damage[String(seat)] ?? {})
    .filter(([, amount]) => amount !== 0)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, amount]) => {
      const [sourceSeat, index] = key.split(':').map(Number) as [number, number];
      const source = state.seats.find((s) => s.seat === sourceSeat);
      const commander = source ? commanderName(source, index) : 'Commander';
      const from = source ? `${seatName(source)} (${commander})` : `Seat ${sourceSeat}`;
      return { key, sourceSeat, commander, from, amount };
    });
}

/** What a screen reader says about a seat, e.g. "Bob, 31 life, 9 commander damage from Atraxa". */
export function seatLabel(state: GameState, seat: Seat, damage: readonly DamageEntry[]): string {
  const parts = [seatName(seat), `${seat.life} life`];
  for (const entry of damage) {
    parts.push(`${entry.amount} commander damage from ${entry.commander}`);
  }
  if (state.active_seat === seat.seat) parts.push('active turn');
  if (seat.elimination_reason) {
    parts.push(`eliminated: ${REASON_LABEL[seat.elimination_reason]}`);
  }
  return parts.join(', ');
}
