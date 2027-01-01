/**
 * Which seats a client may offer to change (S-6.4.3). It mirrors the server's rule for in-game
 * events (S-6.3.3), which stays the authority.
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
