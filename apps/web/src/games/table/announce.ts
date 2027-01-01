import type { GameState, Seat } from '@mtg-stats/game-core';
import { REASON_LABEL, damageReceived, commanderName, seatName } from './seat-info';

const PHASE_MESSAGE = {
  lobby: 'Back in the lobby',
  active: 'The game is on',
  ending: 'The game is ending',
  finished: 'The game is finished',
  abandoned: 'The game was abandoned',
} as const;

function seatChanges(prev: GameState, next: GameState, before: Seat, seat: Seat): string[] {
  const name = seatName(seat);
  const out: string[] = [];
  if (before.life !== seat.life) out.push(`${name}: ${seat.life} life`);
  if (before.poison !== seat.poison) out.push(`${name}: ${seat.poison} poison`);
  if (before.energy !== seat.energy) out.push(`${name}: ${seat.energy} energy`);
  if (before.experience !== seat.experience) out.push(`${name}: ${seat.experience} experience`);
  seat.commander_cast.forEach((casts, i) => {
    if (before.commander_cast[i] !== undefined && before.commander_cast[i] !== casts) {
      out.push(`${name}: ${commanderName(seat, i)} tax ${casts * 2}`);
    }
  });
  const old = new Map(damageReceived(prev, seat.seat).map((d) => [d.key, d.amount]));
  const now = damageReceived(next, seat.seat);
  for (const d of now) {
    if (old.get(d.key) !== d.amount) {
      out.push(`${name}: ${d.amount} commander damage from ${d.from}`);
    }
    old.delete(d.key);
  }
  if (old.size > 0) out.push(`${name}: commander damage removed`);
  if (before.elimination_reason !== seat.elimination_reason) {
    out.push(
      seat.elimination_reason
        ? `${name} is eliminated: ${REASON_LABEL[seat.elimination_reason]}`
        : `${name} is back in the game`,
    );
  }
  return out;
}

/** What changed between two committed states, as one sentence list for the live region. */
export function describeChanges(prev: GameState, next: GameState): string {
  const out: string[] = [];
  const nameOf = (id: number | null) => {
    const seat = next.seats.find((s) => s.seat === id);
    return seat ? seatName(seat) : null;
  };
  if (prev.phase !== next.phase) out.push(PHASE_MESSAGE[next.phase]);
  for (const seat of next.seats) {
    const before = prev.seats.find((s) => s.seat === seat.seat);
    if (before) out.push(...seatChanges(prev, next, before, seat));
    else out.push(`${seatName(seat)} joined`);
  }
  for (const seat of prev.seats) {
    if (!next.seats.some((s) => s.seat === seat.seat)) out.push(`${seatName(seat)} left`);
  }
  if (prev.order.join() !== next.order.join() && prev.seats.length === next.seats.length) {
    out.push('Seating order changed');
  }
  if (prev.active_seat !== next.active_seat) {
    const name = nameOf(next.active_seat);
    if (name) out.push(`${name}'s turn`);
  }
  for (const key of ['monarch', 'initiative'] as const) {
    if (prev[key] === next[key]) continue;
    const name = nameOf(next[key]);
    const what = key === 'monarch' ? 'the monarch' : 'the initiative';
    out.push(name ? `${name} has ${what}` : `Nobody has ${what}`);
  }
  return out.join('. ');
}
