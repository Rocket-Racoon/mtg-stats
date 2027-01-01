import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';

/** The secure-store key of the guest seats taken on this device (S-6.2.2). */
export const GUEST_SEATS_KEY = 'mtgstats.guestSeats'; // key name, not a secret // secrets-check: allow

/** expo-secure-store values are limited to about 2 KB, so only the newest seats are kept. */
const MAX_SEATS_KEPT = 3;
const OPTIONS = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };

export interface GuestSeat {
  gameId: string;
  /** The game-scoped guest token: it opens this game's room only. */
  token: string;
  /** The token's hard expiry (ISO 8601). */
  expiresAt: string;
}

/** By short code, upper case. */
export type GuestSeats = Record<string, GuestSeat>;

interface GuestSeatsState {
  seats: GuestSeats;
  /** False until the stored seats have been read once. */
  loaded: boolean;
  load: () => Promise<void>;
  save: (code: string, seat: GuestSeat) => void;
  forget: (code: string) => void;
}

/** Only well-formed, unexpired entries: stored JSON is never trusted. */
function usable(stored: unknown): GuestSeats {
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

/** Best effort: without storage the seat lasts until the app is closed. */
async function write(seats: GuestSeats): Promise<void> {
  try {
    await SecureStore.setItemAsync(GUEST_SEATS_KEY, JSON.stringify(seats), OPTIONS);
  } catch {
    // Memory keeps the seats.
  }
}

/**
 * A guest has no account, so their token is the only way back to their seat: joining again with the
 * same name would be refused as taken. It is kept in expo-secure-store until it expires.
 */
export const useGuestSeats = create<GuestSeatsState>()((set, get) => ({
  seats: {},
  loaded: false,
  load: async () => {
    if (get().loaded) return;
    let stored: GuestSeats = {};
    try {
      const raw = await SecureStore.getItemAsync(GUEST_SEATS_KEY);
      if (raw) stored = usable(JSON.parse(raw));
    } catch {
      // Unreadable counts as nothing stored.
    }
    // A seat saved while the read was running wins.
    set((state) => ({ seats: { ...stored, ...state.seats }, loaded: true }));
  },
  save: (code, seat) => {
    const others = Object.entries(usable(get().seats)).filter(([key]) => key !== code);
    const seats = Object.fromEntries([...others.slice(1 - MAX_SEATS_KEPT), [code, seat]]);
    set({ seats });
    void write(seats);
  },
  forget: (code) => {
    const seats = Object.fromEntries(Object.entries(get().seats).filter(([key]) => key !== code));
    set({ seats });
    void write(seats);
  },
}));
