import { create } from 'zustand';
import { createJSONStorage, persist, type StateStorage } from 'zustand/middleware';

/** localStorage key of the guest seats taken on this device (S-6.2.2). */
export const GUEST_SEATS_ITEM_NAME = 'mtg-stats-guest-seats';

export interface GuestSeat {
  gameId: string;
  /** The game-scoped guest token: it opens this game's room only. */
  token: string;
  /** The token's hard expiry (ISO 8601). */
  expiresAt: string;
}

interface GuestSeatsState {
  /** By short code, as it appears in `/join/<code>`. */
  seats: Record<string, GuestSeat>;
  save: (code: string, seat: GuestSeat) => void;
  forget: (code: string) => void;
}

/** localStorage behind try/catch: without storage the seat lasts until the page is closed. */
const safeStorage: StateStorage = {
  getItem: (name) => {
    try {
      return localStorage.getItem(name);
    } catch {
      return null;
    }
  },
  setItem: (name, value) => {
    try {
      localStorage.setItem(name, value);
    } catch {
      // Works without storage.
    }
  },
  removeItem: (name) => {
    try {
      localStorage.removeItem(name);
    } catch {
      // Works without storage.
    }
  },
};

export function isUnexpired(seat: GuestSeat): boolean {
  return Date.parse(seat.expiresAt) > Date.now();
}

/** The unexpired seat of this device in the game, if any. */
export function findGuestSeat(
  seats: Record<string, GuestSeat>,
  gameId: string | undefined,
): [code: string, seat: GuestSeat] | undefined {
  return Object.entries(seats).find(([, seat]) => seat.gameId === gameId && isUnexpired(seat));
}

/** Only well-formed, unexpired entries: stored JSON is never trusted. */
function usable(stored: unknown): Record<string, GuestSeat> {
  if (typeof stored !== 'object' || stored === null) return {};
  const entries = Object.entries(stored as Record<string, Partial<GuestSeat> | null>);
  return Object.fromEntries(
    entries.filter(
      (entry): entry is [string, GuestSeat] =>
        typeof entry[1]?.gameId === 'string' &&
        typeof entry[1].token === 'string' &&
        typeof entry[1].expiresAt === 'string' &&
        Date.parse(entry[1].expiresAt) > Date.now(),
    ),
  );
}

/**
 * A guest has no account, so their token is the only way back to their seat after a reload: joining
 * again with the same name would be refused as taken. It is kept on the device until it expires.
 */
export const useGuestSeats = create<GuestSeatsState>()(
  persist(
    (set) => ({
      seats: {},
      save: (code, seat) => {
        set((state) => ({ seats: { ...usable(state.seats), [code]: seat } }));
      },
      forget: (code) => {
        set((state) => ({
          seats: Object.fromEntries(Object.entries(state.seats).filter(([key]) => key !== code)),
        }));
      },
    }),
    {
      name: GUEST_SEATS_ITEM_NAME,
      version: 1,
      storage: createJSONStorage(() => safeStorage),
      partialize: (state) => ({ seats: state.seats }),
      merge: (persisted, current) => ({
        ...current,
        seats: usable((persisted as { seats?: unknown } | null | undefined)?.seats),
      }),
    },
  ),
);
