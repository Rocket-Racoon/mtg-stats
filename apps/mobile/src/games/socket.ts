import { apiOrigin } from '@mtg-stats/api-client';
import type { GameTransport } from '@mtg-stats/game-core';

/** The game socket lives at `/ws` on the API's origin, outside `/api/v1` (CONTRACT.md 9.1). */
export function gameSocketUrl(apiBaseUrl: string, gameId: string): string {
  const origin = apiOrigin(apiBaseUrl).replace(/^http/, 'ws');
  return `${origin}/ws/games/${encodeURIComponent(gameId)}`;
}

function parse(data: unknown): unknown {
  try {
    return JSON.parse(String(data));
  } catch {
    return null; // the engine ignores it
  }
}

/** The sync engine's transport over React Native's `WebSocket`. */
export function socketTransport(url: string): GameTransport {
  return {
    connect(handlers) {
      const socket = new WebSocket(url);
      socket.onopen = () => handlers.onOpen();
      socket.onmessage = (event) => handlers.onMessage(parse(event.data));
      socket.onclose = (event) => handlers.onClose(event.code ?? 1006);
      return {
        send(message) {
          if (socket.readyState === 1) socket.send(JSON.stringify(message)); // 1 = OPEN
        },
        close: () => socket.close(),
      };
    },
  };
}

/**
 * A UUID v4. Hermes has no `crypto.randomUUID`, and an event id only has to be unique (it makes a
 * resend idempotent), so `Math.random` is enough here.
 */
export function createEventId(): string {
  const source = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (typeof source?.randomUUID === 'function') return source.randomUUID();
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = Math.floor(Math.random() * 16);
    return (c === 'x' ? r : (r % 4) + 8).toString(16);
  });
}
