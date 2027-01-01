import { create } from 'zustand';
import { registerUserStateReset } from '../session/user-state';

interface MyPlayerState {
  /**
   * The signed-in user's player id, or null while unknown. No read endpoint returns it yet; the
   * one place the web learns it is `created_by` on a guest the user has just added.
   */
  playerId: string | null;
  setPlayerId: (playerId: string | null) => void;
}

export const useMyPlayerStore = create<MyPlayerState>()((set) => ({
  playerId: null,
  setPlayerId: (playerId) => {
    set({ playerId });
  },
}));

registerUserStateReset(() => {
  useMyPlayerStore.setState({ playerId: null });
});
