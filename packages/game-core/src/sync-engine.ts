/**
 * The optimistic client sync engine (S-6.3.5), shared by web and mobile.
 *
 * It holds the confirmed state (the server's `welcome` snapshot plus the stored events after it)
 * and a queue of pending local events. The displayed state is always rebuilt as
 * confirmed state + pending events. Framework-agnostic and pure in the sense of CONTRACT.md
 * section 7: the socket, the timers, the randomness and the token all come from the caller.
 */

import { canonicalJson, type CanonicalValue } from './canonical-json';
import { apply, replay } from './reducer';
import type { ClientMessage, PresenceEntry, RoomRole, ServerMessage } from './socket-messages';
import { SOCKET_CLOSE_CODES } from './socket-messages';
import { initialState } from './state';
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
/** The server pings every 15 s, so a connection silent for this long is dead. */
export const SILENCE_AFTER_MS = 35000;
/** Further behind than this, the `welcome` snapshot is taken instead of a replay. */
export const SNAPSHOT_AFTER_EVENTS = 500;

/** How far back `loadHistory` reads: under the server's 500, so the reply is never a snapshot. */
export const HISTORY_EVENTS = 400;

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
  /**
   * The stored events this client holds, as an unbroken run in `seq` order that ends at
   * `confirmed.last_seq`; empty while that last event is not here. After `loadHistory` it reaches
   * back `HISTORY_EVENTS` events.
   */
  history: readonly EventEnvelope[];
  pendingCount: number;
  role: RoomRole | null;
  seat: number | null;
  presence: PresenceEntry[];
}

export interface SyncEngine {
  start(): void;
  stop(): void;
  /**
   * Open a fresh connection without waiting for the backoff: the network is back, or the app is in
   * the foreground again. Does nothing once stopped.
   */
  reconnect(): void;
  /** The network is known to be gone: drop the socket now and retry with the usual backoff. */
  connectionLost(): void;
  /**
   * Apply a local action at once and queue it for the server. An event the displayed state cannot
   * accept is not queued and its code is returned.
   */
  submit(event: LocalEvent): SubmitResult;
  /** Ask the server for the events before this client joined, and keep them up to date. */
  loadHistory(): void;
  getSnapshot(): SyncSnapshot;
  subscribe(listener: () => void): () => void;
  /** Server rejections of queued events, for a toast. */
  onReject(listener: (rejection: Rejection) => void): () => void;
}

type Welcome = Extract<ServerMessage, { type: 'welcome' }>;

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
    history: [],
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
  /** A `sync` for the open gap is on its way: the replayed events must not ask again. */
  let gapAsked = false;
  /** The `welcome` held back while the missed events are replayed, until `sync` catches up. */
  let catchUp: { welcome: Welcome; cancel: () => void } | null = null;
  /** The confirmed state cannot take a stored event: only a new snapshot repairs it. */
  let broken = false;
  let cancelSilence: (() => void) | null = null;
  /** Every stored event seen, by seq. The log is append-only, so none ever goes stale. */
  const known = new Map<number, EventEnvelope>();
  let history: readonly EventEnvelope[] = [];
  let wantHistory = false;
  let historyAsked = false;
  /** The whole log was already tried as the base since the last `welcome`. */
  let rebaseTried = false;

  const refreshHistory = () => {
    // Nothing rather than a run that ends early: "the latest event" would be an older one.
    const last = confirmed?.last_seq ?? 0;
    const top = known.has(last) ? last : 0;
    let low = top;
    while (known.has(low - 1)) low -= 1;
    const length = top === 0 ? 0 : top - low + 1;
    if (history.length === length && history.at(-1)?.seq === (top || undefined)) return;
    history = Array.from({ length }, (_, i) => known.get(low + i)!);
  };

  /**
   * With the whole log in hand, fold from the start instead of from the `welcome` snapshot, so a
   * revert of anything older than the snapshot applies here too, without a new `welcome`.
   */
  const rebase = () => {
    if (rebaseTried || confirmed === null || base === null || base.last_seq === 0) return;
    if (history[0]?.seq !== 1 || history.at(-1)!.seq !== confirmed.last_seq) return;
    rebaseTried = true;
    const start = initialState(gameId);
    const result = replay(start, history);
    const json = (state: GameState) => canonicalJson(state as unknown as CanonicalValue);
    if (!result.ok || json(result.state) !== json(confirmed)) return;
    base = start;
    log = [...history];
  };

  const requestHistory = () => {
    if (!wantHistory || historyAsked || !authed || catchUp !== null) return;
    if (connection === null || confirmed === null) return;
    let missing = Math.max(1, confirmed.last_seq - HISTORY_EVENTS + 1);
    while (missing <= confirmed.last_seq && known.has(missing)) missing += 1;
    if (missing > confirmed.last_seq) return;
    historyAsked = true;
    connection.send({ type: 'sync', since: missing - 1 });
  };

  const publish = (change: Partial<SyncSnapshot> = {}) => {
    refreshHistory();
    rebase();
    snapshot = {
      ...snapshot,
      ...change,
      confirmed,
      history,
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
    // Sent by the next `welcome`, or once the replay is done.
    if (!authed || connection === null || catchUp !== null) return;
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
    gapAsked = false;
    historyAsked = false;
    endCatchUp();
  };

  const endCatchUp = () => {
    catchUp?.cancel();
    catchUp = null;
  };

  const disconnect = () => {
    generation += 1;
    authed = false;
    stopTimers();
    cancelSilence?.();
    cancelSilence = null;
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

  /** Restarted by every message from the server. */
  const watchSilence = () => {
    cancelSilence?.();
    cancelSilence = setTimer(() => {
      cancelSilence = null;
      reconnectLater();
    }, SILENCE_AFTER_MS);
  };

  const requestSync = () => {
    connection?.send({ type: 'sync', since: confirmed!.last_seq });
  };

  /** Apply one stored event to the confirmed state. */
  const advance = (event: EventEnvelope): boolean => {
    const result = step(confirmed!, log, event);
    if (!result.ok) return false;
    log.push(event);
    known.set(event.seq!, event);
    confirmed = result.state;
    return true;
  };

  /**
   * Apply every buffered event that is next in line. Only a stored event is ever confirmed, never
   * the envelope sent here: the server may rewrite a payload (`game_started.started_at`). A gap is
   * asked for with `sync`. One that stays open, an ack whose event does not come, or an event this
   * client cannot apply (a revert of something older than the snapshot) is repaired by a new
   * `welcome`.
   */
  const drain = () => {
    if (confirmed === null) return;
    for (;;) {
      const event = future.get(confirmed.last_seq + 1);
      if (event === undefined) break;
      future.delete(event.seq!);
      if (!advance(event)) {
        broken = true;
        reconnectLater();
        return;
      }
      const stored = pending.find((entry) => entry.eventId === event.event_id);
      if (stored) remove(stored);
    }
    if (catchUp !== null) return; // the replay has its own timer
    if (future.size === 0) gapAsked = false;
    else if (!gapAsked && authed) {
      gapAsked = true;
      requestSync();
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

  /** The confirmed state is current: drop what it holds and send the rest of the queue. */
  const resume = (welcome: Welcome) => {
    endCatchUp();
    for (const entry of [...pending]) {
      if (entry.seq !== null && entry.seq <= confirmed!.last_seq) remove(entry);
    }
    drain();
    if (!authed) return;
    for (const entry of pending) if (entry.seq === null) send(entry);
    publish({ status: 'online', role: welcome.role, seat: welcome.seat });
    requestHistory();
  };

  // Known limitation: a snapshot does not say which event_ids it holds, so an event stored before
  // a reconnect but never acked shows twice until the resend's `ack` arrives. A replay has no such
  // gap.
  const adopt = (welcome: Welcome) => {
    base = welcome.state;
    confirmed = welcome.state;
    log = [];
    broken = false;
    rebaseTried = false;
    for (const seq of future.keys()) if (seq <= welcome.last_seq) future.delete(seq);
    resume(welcome);
  };

  /**
   * A client that is behind asks for the missed events and keeps its state until they are in. A
   * `welcome` that comes back instead is the server's snapshot.
   */
  const onWelcome = (message: Welcome) => {
    const snapshotReply = catchUp !== null;
    authed = true;
    attempts = 0;
    refreshNext = false;
    cancelGap?.();
    cancelGap = null;
    gapAsked = false;
    endCatchUp();
    const behind = confirmed === null ? 0 : message.last_seq - confirmed.last_seq;
    // Not for the same `last_seq` again, so a server that only answers snapshots cannot loop.
    if (behind !== 0) historyAsked = false;
    if (snapshotReply || broken || behind <= 0 || behind > SNAPSHOT_AFTER_EVENTS) {
      adopt(message);
      return;
    }
    for (const entry of pending) {
      entry.cancelResend?.();
      entry.cancelResend = null;
    }
    // Without an answer in time, the snapshot in hand is as good.
    catchUp = { welcome: message, cancel: setTimer(() => adopt(message), RESEND_AFTER_MS) };
    requestSync();
    publish({ role: message.role, seat: message.seat });
  };

  const onMessage = (raw: unknown) => {
    if (typeof raw !== 'object' || raw === null) return;
    const message = raw as ServerMessage;
    watchSilence();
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
          known.set(event.seq, event);
          // A replay of old events is published once, when it closes the gap.
          const closes = event.seq === confirmed.last_seq || known.has(event.seq + 1);
          if (!own && !closes) return;
        } else {
          if (own) markStored(own, event.seq);
          future.set(event.seq, event);
          drain();
        }
        if (catchUp !== null && confirmed!.last_seq >= catchUp.welcome.last_seq) {
          resume(catchUp.welcome);
        } else publish();
        return;
      }
      case 'error':
        // A server without `sync`: take the snapshot now.
        if (message.code === 'unknown_message_type' && catchUp !== null) adopt(catchUp.welcome);
        return;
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
    watchSilence();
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

    reconnect() {
      if (stopped) return;
      cancelReconnect?.();
      disconnect();
      attempts = 0;
      connect();
    },

    connectionLost() {
      if (!stopped && connection !== null) reconnectLater();
    },

    loadHistory() {
      wantHistory = true;
      requestHistory();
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
