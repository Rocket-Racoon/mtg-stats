import {
  createSyncEngine,
  type LocalEvent,
  type Rejection,
  type SubmitResult,
  type SyncEngine,
  type SyncSnapshot,
} from '@mtg-stats/game-core';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState } from 'react-native';
import { useStore } from 'zustand';
import { createStore } from 'zustand/vanilla';
import { api } from '../api';
import { env } from '../env';
import { useSessionStore } from '../session/store';
import { createEventId, gameSocketUrl, socketTransport } from './socket';

interface LiveGameData extends SyncSnapshot {
  /** The latest server rejection, shown until the next accepted action. */
  rejection: Rejection | null;
}

export interface LiveGame extends LiveGameData {
  /** Apply an action at once and send it. */
  submit: (event: LocalEvent) => SubmitResult;
}

const INITIAL: LiveGameData = {
  status: 'connecting',
  closeCode: null,
  state: null,
  confirmed: null,
  pendingCount: 0,
  role: null,
  seat: null,
  presence: [],
  history: [],
  rejection: null,
};

/** The access token for the socket, refreshed with the same single-flight refresh as REST. */
async function getToken({ refresh }: { refresh: boolean }): Promise<string | null> {
  const current = useSessionStore.getState().accessToken;
  if (!refresh && current) return current;
  if (!api || !(await api.refreshSession())) return null;
  return useSessionStore.getState().accessToken;
}

/**
 * The live state of one game over its socket (S-6.3.5), from the game-core sync engine and not
 * TanStack Query. A guest passes the game-scoped `guestToken`, which cannot be refreshed. The app
 * reconnects and resyncs when it returns to the foreground.
 */
export function useLiveGame(gameId: string, guestToken?: string): LiveGame {
  const [store] = useState(() => createStore<LiveGameData>()(() => INITIAL));
  const engineRef = useRef<SyncEngine | null>(null);

  useEffect(() => {
    const engine = createSyncEngine({
      gameId,
      transport: socketTransport(gameSocketUrl(env.ok ? env.apiBaseUrl : '', gameId)),
      getToken: guestToken
        ? ({ refresh }) => Promise.resolve(refresh ? null : guestToken)
        : getToken,
      createEventId,
      setTimer: (callback, ms) => {
        const id = setTimeout(callback, ms);
        return () => clearTimeout(id);
      },
      random: Math.random,
    });
    store.setState(INITIAL, true);
    const unsubscribe = engine.subscribe(() => store.setState(engine.getSnapshot()));
    const unsubscribeReject = engine.onReject((rejection) => store.setState({ rejection }));
    engineRef.current = engine;
    engine.start();
    const appState = AppState.addEventListener('change', (next) => {
      if (next === 'active') engine.reconnect();
    });
    return () => {
      appState.remove();
      unsubscribe();
      unsubscribeReject();
      engine.stop();
      engineRef.current = null;
    };
  }, [gameId, guestToken, store]);

  const data = useStore(store);
  const submit = useCallback(
    (event: LocalEvent): SubmitResult => {
      store.setState({ rejection: null });
      return engineRef.current?.submit(event) ?? { ok: false, code: 'not_ready' };
    },
    [store],
  );
  return { ...data, submit };
}
