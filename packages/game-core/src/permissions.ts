/**
 * What a client may offer to do (S-6.4.3, S-6.4.6). It mirrors the server's rules for who may
 * send an event (S-6.3.3), which stay the authority.
 */

import type { RoomRole } from './socket-messages';
import type { GameState } from './types';

export function canChangeLife(
  state: GameState,
  role: RoomRole | null,
  ownSeat: number | null,
  seat: number,
): boolean {
  if (state.phase !== 'active' && state.phase !== 'ending') return false;
  const target = state.seats.find((s) => s.seat === seat);
  if (!target || target.elimination_reason !== null) return false;
  if (role === 'host') return true;
  if (role !== 'player' || ownSeat === null) return false;
  return state.settings.trust_mode === 'casual' || ownSeat === seat;
}

/** "Pass turn": the active seat's player or the host (S-6.4.6). */
export function canPassTurn(
  state: GameState,
  role: RoomRole | null,
  ownSeat: number | null,
): boolean {
  if (state.phase !== 'active') return false;
  if (role === 'host') return true;
  return role === 'player' && ownSeat !== null && ownSeat === state.active_seat;
}

/** "Concede", offered for the caller's own seat only, while it is still in the game (S-6.4.6). */
export function canConcede(
  state: GameState,
  role: RoomRole | null,
  ownSeat: number | null,
  seat: number,
): boolean {
  if (state.phase !== 'active' || ownSeat !== seat) return false;
  if (role !== 'host' && role !== 'player') return false;
  return state.seats.some((s) => s.seat === seat && s.elimination_reason === null);
}

/**
 * "Deal damage" from `source` (S-6.4.4): the caller's own seat, or any seat for the host of a table
 * run from one device (`host_all`). The source and its damage are credited together, so the seat
 * must still be in the game.
 */
export function canDealFrom(
  state: GameState,
  role: RoomRole | null,
  ownSeat: number | null,
  source: number,
): boolean {
  if (state.phase !== 'active' && state.phase !== 'ending') return false;
  if (!state.seats.some((s) => s.seat === source && s.elimination_reason === null)) return false;
  if (role === 'host') return state.control_mode === 'host_all' || ownSeat === source;
  return role === 'player' && ownSeat === source;
}
