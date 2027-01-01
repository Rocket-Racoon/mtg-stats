import {
  createSyncEngine,
  type LocalEvent,
  type Rejection,
  type SubmitResult,
  type SyncEngine,
  type SyncSnapshot,
} from '@mtg-stats/game-core';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useStore } from 'zustand';
import { createStore } from 'zustand/vanilla';
import { api } from '../api';
import { env } from '../env';
import { useSessionStore } from '../session/store';
import { browserTransport, createEventId, gameSocketUrl } from './browser-transport';

interface LiveGameData extends SyncSnapshot {
  /** The latest server rejection, for a toast; null once dismissed. */
  rejection: Rejection | null;
}

export interface LiveGame extends LiveGameData {
  /** Apply an action at once and send it. */
  submit: (event: LocalEvent) => SubmitResult;
  dismissRejection: () => void;
}

const INITIAL: LiveGameData = {
  status: 'connecting',
  closeCode: null,
  state: null,
  confirmed: null,
  history: [],
  pendingCount: 0,
  role: null,
  seat: null,
  presence: [],
  rejection: null,
};

/** The access token for the socket, refreshed with the same single-flight refresh as REST. */
async function getToken({ refresh }: { refresh: boolean }): Promise<string | null> {
  const current = useSessionStore.getState().accessToken;
  if (!refresh && current) return current;
  if (!(await api.refreshSession())) return null;
  return useSessionStore.getState().accessToken;
}

/**
 * The live state of one game over its socket (S-6.3.5). The server-confirmed and optimistic
 * states come from the game-core sync engine, not from TanStack Query.
 *
 * A guest passes the game-scoped `guestToken` of their seat (S-6.2.2). It cannot be refreshed, so
 * once the server refuses it the connection closes with 4401.
 */
export function useLiveGame(gameId: string, guestToken?: string): LiveGame {
  const [store] = useState(() => createStore<LiveGameData>()(() => INITIAL));
  const engineRef = useRef<SyncEngine | null>(null);

  useEffect(() => {
    const engine = createSyncEngine({
      gameId,
      transport: browserTransport(gameSocketUrl(env.apiBaseUrl, gameId)),
      getToken: guestToken
        ? ({ refresh }) => Promise.resolve(refresh ? null : guestToken)
        : getToken,
      createEventId,
      setTimer: (callback, ms) => {
        const id = window.setTimeout(callback, ms);
        return () => window.clearTimeout(id);
      },
      random: Math.random,
    });
    store.setState(INITIAL, true);
    const unsubscribe = engine.subscribe(() => store.setState(engine.getSnapshot()));
    const unsubscribeReject = engine.onReject((rejection) => store.setState({ rejection }));
    engineRef.current = engine;
    engine.start();
    // Undo and the recent actions need the events from before this client joined (S-6.6.3).
    engine.loadHistory();
    // Don't sit out the backoff once the network is back (S-6.3.6).
    const online = () => engine.reconnect();
    const offline = () => engine.connectionLost();
    window.addEventListener('online', online);
    window.addEventListener('offline', offline);
    return () => {
      window.removeEventListener('online', online);
      window.removeEventListener('offline', offline);
      unsubscribe();
      unsubscribeReject();
      engine.stop();
      engineRef.current = null;
    };
  }, [gameId, guestToken, store]);

  const data = useStore(store);
  const submit = useCallback(
    (event: LocalEvent): SubmitResult =>
      engineRef.current?.submit(event) ?? { ok: false, code: 'not_ready' },
    [],
  );
  const dismissRejection = useCallback(() => store.setState({ rejection: null }), [store]);
  return { ...data, submit, dismissRejection };
}
