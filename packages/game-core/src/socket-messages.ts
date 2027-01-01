/** Messages of the live game socket, `/ws/games/{id}`. See CONTRACT.md section 9. */

import type {
  EventEnvelope,
  EventPayloads,
  EventType,
  GameEvent,
  GameState,
  ReducerErrorCode,
  ServerRejectCode,
} from './types';

export type RoomRole = 'host' | 'player' | 'spectator';

/** One participant connected to the room. */
export interface PresenceEntry {
  player_id: string;
  role: RoomRole;
  seat: number | null;
}

// ---------------------------------------------------------------------------
// Client to server
// ---------------------------------------------------------------------------

export const CLIENT_MESSAGE_TYPES = ['auth', 'pong', 'submit', 'sync'] as const;

export interface AuthMessage {
  type: 'auth';
  /** A user access token or a guest token. */
  token: string;
}

export interface PongMessage {
  type: 'pong';
}

/** The parts of an envelope a client sends; the message's own `type` is `submit`. */
export type SubmittedEvent = {
  [T in EventType]: Pick<EventEnvelope<T, EventPayloads[T]>, 'event_id' | 'type' | 'payload'>;
}[EventType];

/** Served from S-6.3.3. */
export interface SubmitMessage {
  type: 'submit';
  event: SubmittedEvent;
}

/** Served from S-6.3.3. Asks for the events after `since`. */
export interface SyncMessage {
  type: 'sync';
  since: number;
}

export type ClientMessage = AuthMessage | PongMessage | SubmitMessage | SyncMessage;

// ---------------------------------------------------------------------------
// Server to client
// ---------------------------------------------------------------------------

export const SERVER_MESSAGE_TYPES = [
  'welcome',
  'presence',
  'ping',
  'auth_expired',
  'error',
  'ack',
  'reject',
  'event',
] as const;

export interface WelcomeMessage {
  type: 'welcome';
  role: RoomRole;
  seat: number | null;
  /** The game as of `last_seq`. */
  state: GameState;
  last_seq: number;
}

export interface PresenceMessage {
  type: 'presence';
  connected: PresenceEntry[];
}

export interface PingMessage {
  type: 'ping';
}

export interface AuthExpiredMessage {
  type: 'auth_expired';
}

export const SOCKET_ERROR_CODES = [
  'invalid_message',
  'unknown_message_type',
  'auth_expired',
] as const;
export type SocketErrorCode = (typeof SOCKET_ERROR_CODES)[number];

export interface ErrorMessage {
  type: 'error';
  code: SocketErrorCode;
}

/** Served from S-6.3.3. */
export interface AckMessage {
  type: 'ack';
  event_id: string;
  seq: number;
  /** Only in the ack of an `event_reverted`: the seqs the revert made invalid (S-6.6.1). */
  voided?: number[];
}

/** Served from S-6.3.3. Nothing was stored. */
export interface RejectMessage {
  type: 'reject';
  event_id: string;
  code: ReducerErrorCode | ServerRejectCode;
}

/** An accepted event, with the `seq` and `ts` the server assigned. Served from S-6.3.3. */
export interface EventMessage {
  type: 'event';
  event: GameEvent & { seq: number; ts: string };
}

export type ServerMessage =
  | WelcomeMessage
  | PresenceMessage
  | PingMessage
  | AuthExpiredMessage
  | ErrorMessage
  | AckMessage
  | RejectMessage
  | EventMessage;

// ---------------------------------------------------------------------------
// Close codes
// ---------------------------------------------------------------------------

/** Codes the server closes the socket with. */
export const SOCKET_CLOSE_CODES = {
  going_away: 1001,
  unsupported_data: 1003,
  too_big: 1009,
  internal_error: 1011,
  unauthenticated: 4401,
  forbidden: 4403,
  not_found: 4404,
} as const;
export type SocketCloseCode = (typeof SOCKET_CLOSE_CODES)[keyof typeof SOCKET_CLOSE_CODES];
