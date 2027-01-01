/**
 * The optimistic client sync engine (S-6.3.5), shared by web and mobile.
 *
 * It holds the confirmed state (the server's `welcome` snapshot plus the stored events after it)
 * and a queue of pending local events. The displayed state is always rebuilt as
 * confirmed state + pending events. Framework-agnostic and pure in the sense of CONTRACT.md
 * section 7: the socket, the timers, the randomness and the token all come from the caller.
 */

import { apply, replay } from './reducer';
import type { ClientMessage, PresenceEntry, RoomRole, ServerMessage } from './socket-messages';
import { SOCKET_CLOSE_CODES } from './socket-messages';
import { SCHEMA_VERSION } from './types';
import type {
  ApplyResult,
  EventEnvelope,
  EventPayloads,
  EventType,
  GameState,
  ReducerErrorCode,
  ServerRejectCode,
} from './types';

// ---------------------------------------------------------------------------
// What the caller provides
// ---------------------------------------------------------------------------

export interface TransportHandlers {
  onOpen(): void;
  /** One server message, already parsed from JSON. */
  onMessage(message: unknown): void;
  /** The connection is gone, whoever closed it. */
  onClose(code: number): void;
}

export interface TransportConnection {
  send(message: ClientMessage): void;
  close(): void;
}

export interface GameTransport {
  /** Open one connection to the game's room. Called again for every reconnect. */
  connect(handlers: TransportHandlers): TransportConnection;
}

export interface SyncEngineOptions {
  gameId: string;
  transport: GameTransport;
  /**
   * The token for `auth`. With `refresh`, the current one was refused or has expired. Resolve null
   * when the session is over (the engine then stops); reject on a transient failure.
   */
  getToken(options: { refresh: boolean }): Promise<string | null>;
  /** A new UUID v4. */
  createEventId(): string;
  /** Run `callback` after `ms`; returns a function that cancels it. */
  setTimer(callback: () => void, ms: number): () => void;
  /** A number in [0, 1), for the reconnect jitter. */
  random(): number;
}

// ---------------------------------------------------------------------------
// What the caller sees
// ---------------------------------------------------------------------------

export const RESEND_AFTER_MS = 5000;

const RECONNECT_BASE_MS = 500;
const RECONNECT_MAX_MS = 10000;

/** A local action: the engine adds the `event_id`. */
export type LocalEvent = {
  [T in EventType]: { type: T; payload: EventPayloads[T] };
}[EventType];

export type SubmitResult =
  { ok: true; eventId: string } | { ok: false; code: ReducerErrorCode | 'not_ready' };

export interface Rejection {
  eventId: string;
  code: ReducerErrorCode | ServerRejectCode;
}

/** `closed` is final: stopped, signed out, not allowed or no such game. */
export type ConnectionStatus = 'connecting' | 'online' | 'offline' | 'closed';

export interface SyncSnapshot {
  status: ConnectionStatus;
  /** The close code that made the engine give up, else null. */
  closeCode: number | null;
  /** The state to display: confirmed plus pending. Null until the first `welcome`. */
  state: GameState | null;
  /** The state the server has confirmed. */
  confirmed: GameState | null;
  pendingCount: number;
  role: RoomRole | null;
  seat: number | null;
  presence: PresenceEntry[];
}

export interface SyncEngine {
  start(): void;
  stop(): void;
  /**
   * Apply a local action at once and queue it for the server. An event the displayed state cannot
   * accept is not queued and its code is returned.
   */
  submit(event: LocalEvent): SubmitResult;
  getSnapshot(): SyncSnapshot;
  subscribe(listener: () => void): () => void;
  /** Server rejections of queued events, for a toast. */
  onReject(listener: (rejection: Rejection) => void): () => void;
}

interface Pending {
  eventId: string;
  envelope: EventEnvelope;
  /** The server's seq once it is known to be stored; it stays pending until that event is here. */
  seq: number | null;
  cancelResend: (() => void) | null;
}

export function createSyncEngine(options: SyncEngineOptions): SyncEngine {
  const { gameId, transport, setTimer } = options;

  let snapshot: SyncSnapshot = {
    status: 'connecting',
    closeCode: null,
    state: null,
    confirmed: null,
    pendingCount: 0,
    role: null,
    seat: null,
    presence: [],
  };
  const listeners = new Set<() => void>();
  const rejectListeners = new Set<(rejection: Rejection) => void>();

  /** The last `welcome` state and the stored events after it: reverts are resolved over them. */
  let base: GameState | null = null;
  let log: EventEnvelope[] = [];
  let confirmed: GameState | null = null;
  let pending: Pending[] = [];
  /** Stored events that arrived before the ones ahead of them. */
  const future = new Map<number, EventEnvelope>();

  let connection: TransportConnection | null = null;
  /** Bumped for every connection, so a late callback of an old one is ignored. */
  let generation = 0;
  /** True between `welcome` and the loss of the connection or of the token. */
  let authed = false;
  let stopped = true;
  let refreshNext = false;
  let attempts = 0;
  let cancelReconnect: (() => void) | null = null;
  let cancelGap: (() => void) | null = null;
  /** The confirmed seq the gap timer was armed at: any progress restarts it. */
  let gapAt = 0;

  const publish = (change: Partial<SyncSnapshot> = {}) => {
    snapshot = {
      ...snapshot,
      ...change,
      confirmed,
      state: displayed(),
      pendingCount: pending.length,
    };
    for (const listener of listeners) listener();
  };

  /** `events` on top of `state`; a revert needs the whole log (CONTRACT.md 6.5). */
  const step = (
    state: GameState,
    events: readonly EventEnvelope[],
    event: EventEnvelope,
  ): ApplyResult => {
    if (event.type !== 'event_reverted') return apply(state, event);
    return replay(base!, [...events, event]);
  };

  /** Confirmed state plus the pending events; one that no longer applies is left out. */
  const fold = (): { state: GameState; events: EventEnvelope[] } => {
    let state = confirmed!;
    const events = [...log];
    for (const { envelope } of pending) {
      const result = step(state, events, envelope);
      if (!result.ok) continue;
      state = result.state;
      events.push(envelope);
    }
    return { state, events };
  };

  const displayed = (): GameState | null => (confirmed === null ? null : fold().state);

  const remove = (entry: Pending) => {
    entry.cancelResend?.();
    pending = pending.filter((other) => other !== entry);
  };

  const markStored = (entry: Pending, seq: number) => {
    entry.cancelResend?.();
    entry.cancelResend = null;
    entry.seq = seq;
  };

  const send = (entry: Pending) => {
    entry.cancelResend?.();
    entry.cancelResend = null;
    if (!authed || connection === null) return; // the next `welcome` sends it
    const { event_id, type, payload } = entry.envelope;
    connection.send({
      type: 'submit',
      event: { event_id, type, payload } as Extract<ClientMessage, { type: 'submit' }>['event'],
    });
    entry.cancelResend = setTimer(() => send(entry), RESEND_AFTER_MS);
  };

  const stopTimers = () => {
    for (const entry of pending) {
      entry.cancelResend?.();
      entry.cancelResend = null;
    }
    cancelGap?.();
    cancelGap = null;
  };

  const disconnect = () => {
    generation += 1;
    authed = false;
    stopTimers();
    const old = connection;
    connection = null;
    old?.close();
  };

  const giveUp = (closeCode: number | null) => {
    stopped = true;
    cancelReconnect?.();
    cancelReconnect = null;
    disconnect();
    publish({ status: 'closed', closeCode });
  };

  const reconnectLater = () => {
    disconnect();
    const delay = Math.min(RECONNECT_BASE_MS * 2 ** attempts, RECONNECT_MAX_MS);
    attempts += 1;
    const jittered = Math.min(delay * (0.8 + 0.4 * options.random()), RECONNECT_MAX_MS);
    cancelReconnect = setTimer(connect, jittered);
    publish({ status: 'offline' });
  };

  /** Apply one stored event to the confirmed state. */
  const advance = (event: EventEnvelope): boolean => {
    const result = step(confirmed!, log, event);
    if (!result.ok) return false;
    log.push(event);
    confirmed = result.state;
    return true;
  };

  /**
   * Apply every buffered event that is next in line. Only a stored event is ever confirmed, never
   * the envelope sent here: the server may rewrite a payload (`game_started.started_at`). A gap,
   * an ack whose event does not come, or an event this client cannot apply (a revert of something
   * older than the snapshot) is repaired by a new `welcome`.
   */
  const drain = () => {
    if (confirmed === null) return;
    for (;;) {
      const event = future.get(confirmed.last_seq + 1);
      if (event === undefined) break;
      future.delete(event.seq!);
      if (!advance(event)) {
        reconnectLater();
        return;
      }
      const stored = pending.find((entry) => entry.eventId === event.event_id);
      if (stored) remove(stored);
    }
    const waiting = future.size > 0 || pending.some((entry) => entry.seq !== null);
    if (!waiting || gapAt !== confirmed.last_seq) {
      cancelGap?.();
      cancelGap = null;
    }
    if (waiting && cancelGap === null) {
      gapAt = confirmed.last_seq;
      cancelGap = setTimer(() => {
        cancelGap = null;
        reconnectLater();
      }, RESEND_AFTER_MS);
    }
  };

  const onWelcome = (message: Extract<ServerMessage, { type: 'welcome' }>) => {
    base = message.state;
    confirmed = message.state;
    log = [];
    authed = true;
    attempts = 0;
    refreshNext = false;
    cancelGap?.();
    cancelGap = null;
    for (const seq of future.keys()) if (seq <= message.last_seq) future.delete(seq);
    for (const entry of [...pending]) {
      if (entry.seq !== null && entry.seq <= message.last_seq) remove(entry);
    }
    drain();
    if (!authed) return;
    // Known limitation: the snapshot does not say which event_ids it holds, so an event stored
    // before a reconnect but never acked shows twice until the resend's `ack` arrives.
    for (const entry of pending) if (entry.seq === null) send(entry);
    publish({ status: 'online', role: message.role, seat: message.seat });
  };

  const onMessage = (raw: unknown) => {
    if (typeof raw !== 'object' || raw === null) return;
    const message = raw as ServerMessage;
    switch (message.type) {
      case 'welcome':
        onWelcome(message);
        return;
      case 'presence':
        publish({ presence: message.connected });
        return;
      case 'ping':
        connection?.send({ type: 'pong' });
        return;
      case 'auth_expired':
        authed = false;
        stopTimers();
        void authenticate(true);
        return;
      case 'event': {
        const event = message.event as unknown as EventEnvelope & { seq: number };
        const own = pending.find((entry) => entry.eventId === event.event_id);
        if (confirmed !== null && event.seq <= confirmed.last_seq) {
          if (own) remove(own);
        } else {
          if (own) markStored(own, event.seq);
          future.set(event.seq, event);
          drain();
        }
        publish();
        return;
      }
      case 'ack': {
        const own = pending.find((entry) => entry.eventId === message.event_id);
        if (!own) return; // the broadcast came first
        if (confirmed !== null && message.seq <= confirmed.last_seq) remove(own);
        else {
          markStored(own, message.seq);
          drain();
        }
        publish();
        return;
      }
      case 'reject': {
        const own = pending.find((entry) => entry.eventId === message.event_id);
        if (!own) return;
        remove(own);
        publish();
        for (const listener of rejectListeners) {
          listener({ eventId: own.eventId, code: message.code });
        }
        return;
      }
    }
  };

  const authenticate = async (refresh: boolean) => {
    const mine = generation;
    let token: string | null;
    try {
      token = await options.getToken({ refresh });
    } catch {
      if (mine === generation) reconnectLater();
      return;
    }
    if (mine !== generation) return;
    if (token === null) giveUp(SOCKET_CLOSE_CODES.unauthenticated);
    else connection?.send({ type: 'auth', token });
  };

  const onClose = (code: number) => {
    if (code === SOCKET_CLOSE_CODES.forbidden || code === SOCKET_CLOSE_CODES.not_found) {
      giveUp(code);
      return;
    }
    if (code === SOCKET_CLOSE_CODES.unauthenticated) refreshNext = true;
    connection = null;
    reconnectLater();
  };

  function connect() {
    cancelReconnect = null;
    if (stopped) return;
    generation += 1;
    const mine = generation;
    future.clear();
    const current = (run: () => void) => {
      if (mine === generation) run();
    };
    connection = transport.connect({
      onOpen: () => current(() => void authenticate(refreshNext)),
      onMessage: (message) => current(() => onMessage(message)),
      onClose: (code) => current(() => onClose(code)),
    });
    publish({ status: 'connecting' });
  }

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      attempts = 0;
      connect();
    },

    stop() {
      if (!stopped) giveUp(null);
    },

    submit(local) {
      if (stopped || confirmed === null) return { ok: false, code: 'not_ready' };
      // A pending event's seq is only a guess: a revert aimed at it could undo someone else's.
      if (local.type === 'event_reverted' && local.payload.target_seq > confirmed.last_seq) {
        return { ok: false, code: 'not_revertible' };
      }
      const eventId = options.createEventId();
      // The server sets the real actor; no reducer reads it.
      const envelope: EventEnvelope = {
        event_id: eventId,
        game_id: gameId,
        type: local.type,
        payload: local.payload as Record<string, unknown>,
        actor: { kind: 'system', player_id: null },
        on_behalf_of_seat: null,
        v: SCHEMA_VERSION,
      };
      const current = fold();
      const result = step(current.state, current.events, envelope);
      // A revert of an event older than the snapshot cannot be checked here: let the server decide.
      const unknowable =
        local.type === 'event_reverted' && local.payload.target_seq <= base!.last_seq;
      if (!result.ok && !unknowable) return { ok: false, code: result.error.code };
      const entry: Pending = { eventId, envelope, seq: null, cancelResend: null };
      pending.push(entry);
      publish();
      send(entry);
      return { ok: true, eventId };
    },

    getSnapshot: () => snapshot,

    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },

    onReject(listener) {
      rejectListeners.add(listener);
      return () => rejectListeners.delete(listener);
    },
  };
}
