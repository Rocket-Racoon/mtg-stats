import { initialState, type ClientMessage, type GameState } from '@mtg-stats/game-core';
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api';
import { useSessionStore } from '../session/store';
import { createEventId, gameSocketUrl } from './browser-transport';
import { useLiveGame } from './useLiveGame';

const GAME = '018f0000-0000-7000-8000-000000000001';

class FakeWebSocket {
  static readonly OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: ClientMessage[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  constructor(readonly url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(JSON.parse(data) as ClientMessage);
  }

  close() {
    this.readyState = 3;
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  receive(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

const lobby: GameState = {
  ...initialState(GAME),
  seats: [
    {
      seat: 1,
      player_id: null,
      name: 'A',
      deck_version_id: null,
      commanders: [{ card_id: null, name: '' }],
      life: 40,
      poison: 0,
      energy: 0,
      experience: 0,
      commander_cast: [0],
      elimination_reason: null,
      eliminated_by: null,
      eliminated_at_seq: null,
      eliminated_round: null,
      elimination_cause: null,
    },
  ],
  order: [1],
  phase: 'active',
  active_seat: 1,
  first_seat: 1,
  last_seq: 1,
};

const welcome = { type: 'welcome', role: 'host', seat: 1, state: lobby, last_seq: 1 };

async function join() {
  const hook = renderHook(() => useLiveGame(GAME));
  const socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => socket.open());
  act(() => socket.receive(welcome));
  return { ...hook, socket };
}

describe('useLiveGame', () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal('WebSocket', FakeWebSocket);
    useSessionStore.getState().signIn('access-1');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('authenticates with the access token and exposes the snapshot', async () => {
    const { result, socket } = await join();

    expect(socket.url).toBe(`ws://localhost:8000/ws/games/${GAME}`);
    expect(socket.sent).toEqual([
      { type: 'auth', token: 'access-1' },
      { type: 'sync', since: 0 },
    ]);
    expect(result.current).toMatchObject({ status: 'online', role: 'host', seat: 1 });
  });

  it('shows an action at once, then rolls back and reports a rejection', async () => {
    const { result, socket } = await join();

    act(() => {
      result.current.submit({ type: 'life_changed', payload: { seat: 1, delta: -4 } });
    });
    expect(result.current.state?.seats[0]?.life).toBe(36);
    const sent = socket.sent.at(-1) as Extract<ClientMessage, { type: 'submit' }>;

    act(() => socket.receive({ type: 'reject', event_id: sent.event.event_id, code: 'forbidden' }));

    expect(result.current.state?.seats[0]?.life).toBe(40);
    expect(result.current.rejection?.code).toBe('forbidden');
    act(() => result.current.dismissRejection());
    expect(result.current.rejection).toBeNull();
  });

  it('refreshes the access token on auth_expired', async () => {
    vi.spyOn(api, 'refreshSession').mockImplementation(async () => {
      useSessionStore.getState().setAccessToken('access-2');
      return true;
    });
    const { socket } = await join();

    await act(async () => socket.receive({ type: 'auth_expired' }));

    expect(socket.sent.at(-1)).toEqual({ type: 'auth', token: 'access-2' });
  });

  it('drops the socket when the network goes and reconnects when it is back', async () => {
    const { result, socket } = await join();

    act(() => void window.dispatchEvent(new Event('offline')));
    expect(result.current.status).toBe('offline');
    expect(socket.readyState).toBe(3);

    act(() => void window.dispatchEvent(new Event('online')));
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it('closes the socket on unmount', async () => {
    const { unmount, socket } = await join();
    unmount();
    expect(socket.readyState).toBe(3);
  });

  it('builds a secure URL for an https API', () => {
    expect(gameSocketUrl('https://example.test/api/v1', GAME)).toBe(
      `wss://example.test/ws/games/${GAME}`,
    );
  });

  it('makes a UUID v4 without randomUUID', () => {
    const real = globalThis.crypto;
    vi.stubGlobal('crypto', { getRandomValues: real.getRandomValues.bind(real) });
    expect(createEventId()).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
    );
  });
});
