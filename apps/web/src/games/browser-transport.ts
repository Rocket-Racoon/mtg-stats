import { apiOrigin } from '@mtg-stats/api-client';
import type { GameTransport } from '@mtg-stats/game-core';

/** The game socket lives at `/ws` on the API's origin, outside `/api/v1` (CONTRACT.md 9.1). */
export function gameSocketUrl(apiBaseUrl: string, gameId: string): string {
  const url = new URL(
    `/ws/games/${encodeURIComponent(gameId)}`,
    new URL(apiOrigin(apiBaseUrl) || '/', window.location.origin),
  );
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  return url.toString();
}

function parse(data: unknown): unknown {
  try {
    return JSON.parse(String(data));
  } catch {
    return null; // the engine ignores it
  }
}

/** The sync engine's transport over the browser `WebSocket`. */
export function browserTransport(url: string): GameTransport {
  return {
    connect(handlers) {
      const socket = new WebSocket(url);
      socket.onopen = () => handlers.onOpen();
      socket.onmessage = (event) => handlers.onMessage(parse(event.data));
      socket.onclose = (event) => handlers.onClose(event.code);
      return {
        send(message) {
          if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
        },
        close: () => socket.close(),
      };
    },
  };
}

/** A UUID v4. `randomUUID` needs a secure context, which a phone on the LAN over http is not. */
export function createEventId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6]! & 0x0f) | 0x40;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
