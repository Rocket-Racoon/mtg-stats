import { describe, expect, it, vi } from 'vitest';
import { canonicalJson, type CanonicalValue } from './canonical-json';
import { GAME_ID, make, seated } from './lobby.test.helpers';
import { replay } from './reducer';
import type { ClientMessage, ServerMessage } from './socket-messages';
import { initialState } from './state';
import {
  createSyncEngine,
  type Rejection,
  type TransportHandlers,
  HISTORY_EVENTS,
  RESEND_AFTER_MS,
  SNAPSHOT_AFTER_EVENTS,
} from './sync-engine';
import type { EventEnvelope, GameState } from './types';

/** A seeded PRNG, so a failing interleaving can be replayed. */
function prng(seed: number): () => number {
  let s = seed;
  return () => {
    s = (s * 48271) % 2147483647;
    return s / 2147483647;
  };
}

const canon = (state: GameState | null) => canonicalJson(state as unknown as CanonicalValue);

/** The log every game here starts from: two seats, seat 1 to play. */
const SETUP: EventEnvelope[] = [
  make('seat_joined', { seat: 1, player_id: null, name: 'A' }),
  make('seat_joined', { seat: 2, player_id: null, name: 'B' }),
  make('game_started', { first_seat: 1, started_at: '2026-11-21T12:00:00.000Z' }),
].map((e, i) => ({ ...e, seq: i + 1 }));

const SERVER_STARTED_AT = '2027-01-01T00:00:00.000Z';

/** The server of #575: dedupe by event_id, reduce over the log, ack the sender, broadcast. */
class FakeServer {
  log: EventEnvelope[];
  clients: FakeSocket[] = [];
  forceReject: string | null = null;
  /** What `sync` does: the contract, a server without it (today's), silence, or a snapshot. */
  sync: 'replay' | 'unsupported' | 'silent' | 'snapshot' = 'replay';

  constructor(log: readonly EventEnvelope[] = SETUP) {
    this.log = [...log];
  }

  get state(): GameState {
    const result = replay(initialState(GAME_ID), this.log);
    if (!result.ok) throw new Error(result.error.code);
    return result.state;
  }

  receive(socket: FakeSocket, message: ClientMessage) {
    if (message.type === 'auth') {
      const state = this.state;
      socket.push({
        type: 'welcome',
        role: 'player',
        seat: 1,
        state,
        last_seq: state.last_seq,
      });
    }
    if (message.type === 'sync') {
      if (this.sync === 'replay') {
        for (const event of this.log.slice(message.since)) {
          socket.push({ type: 'event', event: event as never });
        }
      }
      if (this.sync === 'unsupported') {
        socket.push({ type: 'error', code: 'unknown_message_type' });
      }
      if (this.sync === 'snapshot') {
        const state = this.state;
        socket.push({ type: 'welcome', role: 'player', seat: 1, state, last_seq: state.last_seq });
      }
    }
    if (message.type !== 'submit') return;
    const { event_id, type, payload } = message.event;
    const stored = this.log.find((e) => e.event_id === event_id);
    if (stored) {
      socket.push({ type: 'ack', event_id, seq: stored.seq! });
      return;
    }
    // As the real server, which sets the start time itself.
    const written =
      type === 'game_started' ? { ...payload, started_at: SERVER_STARTED_AT } : payload;
    const event = make(type, written as Record<string, unknown>, {
      event_id,
      seq: this.log.length + 1,
      ts: '2026-11-21T12:00:01.000Z',
    });
    const result = replay(initialState(GAME_ID), [...this.log, event]);
    if (!result.ok || this.forceReject !== null) {
      const code = result.ok ? this.forceReject! : result.error.code;
      socket.push({ type: 'reject', event_id, code: code as 'forbidden' });
      return;
    }
    this.log.push(event);
    this.broadcast(event);
    socket.push({ type: 'ack', event_id, seq: event.seq! });
  }

  broadcast(event: EventEnvelope) {
    for (const client of this.clients) {
      if (client.open) client.push({ type: 'event', event: event as never });
    }
  }
}

/** One connection. Both directions are queues, so a test decides what arrives and when. */
class FakeSocket {
  open = true;
  sent: ClientMessage[] = [];
  up: ClientMessage[] = [];
  down: ServerMessage[] = [];

  constructor(
    readonly server: FakeServer,
    readonly handlers: TransportHandlers,
  ) {}

  push(message: ServerMessage) {
    // A copy, as over the wire.
    this.down.push(JSON.parse(JSON.stringify(message)) as ServerMessage);
  }

  toServer() {
    this.server.receive(this, this.up.shift()!);
  }

  toClient() {
    this.handlers.onMessage(this.down.shift()!);
  }

  deliver() {
    while (this.open && (this.up.length || this.down.length)) {
      if (this.up.length) this.toServer();
      if (this.down.length) this.toClient();
    }
  }

  drop(code = 1006) {
    this.open = false;
    this.handlers.onClose(code);
  }
}

let ids = 0;
const tick = () => Promise.resolve();

interface Timer {
  at: number;
  run: () => void;
}

function client(server: FakeServer) {
  const sockets: FakeSocket[] = [];
  const timers = new Set<Timer>();
  const rejections: Rejection[] = [];
  let now = 0;
  const getToken = vi.fn(async ({ refresh }: { refresh: boolean }): Promise<string | null> => {
    return refresh ? 'fresh' : 'token';
  });
  const engine = createSyncEngine({
    gameId: GAME_ID,
    getToken,
    createEventId: () => `00000000-0000-4000-9000-${String(++ids).padStart(12, '0')}`,
    random: () => 0.5,
    setTimer: (run, ms) => {
      const timer = { at: now + ms, run };
      timers.add(timer);
      return () => timers.delete(timer);
    },
    transport: {
      connect(handlers) {
        const socket = new FakeSocket(server, handlers);
        sockets.push(socket);
        server.clients.push(socket);
        return {
          send: (message) => {
            socket.sent.push(message);
            socket.up.push(message);
          },
          close: () => {
            socket.open = false;
          },
        };
      },
    },
  });
  engine.onReject((r) => rejections.push(r));
  return {
    engine,
    getToken,
    rejections,
    get socket() {
      return sockets[sockets.length - 1]!;
    },
    sockets,
    get snapshot() {
      return engine.getSnapshot();
    },
    advance(ms: number) {
      now += ms;
      for (const timer of [...timers].filter((t) => t.at <= now)) {
        if (timers.delete(timer)) timer.run();
      }
    },
    async open() {
      this.socket.handlers.onOpen();
      await tick();
      this.socket.deliver();
    },
    async join() {
      engine.start();
      await this.open();
    },
    life(delta: number, seat = 1) {
      return engine.submit({ type: 'life_changed', payload: { seat, delta } });
    },
  };
}

const lifeOf = (state: GameState | null, seat = 1) => state!.seats[seat - 1]!.life;

const remote = (server: FakeServer, delta: number, seat = 2) => {
  const event = make('life_changed', { seat, delta }, { seq: server.log.length + 1 });
  server.log.push(event);
  server.broadcast(event);
};

const submits = (socket: FakeSocket) => socket.sent.filter((m) => m.type === 'submit');

describe('sync engine', () => {
  it('shows a local action before any reply and queues it', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();

    const started = performance.now();
    expect(a.life(-3)).toMatchObject({ ok: true });

    expect(performance.now() - started).toBeLessThan(50);
    expect(lifeOf(a.snapshot.state)).toBe(37);
    expect(lifeOf(a.snapshot.confirmed)).toBe(40);
    expect(a.snapshot.pendingCount).toBe(1);
  });

  it('rebuilds as confirmed + remote + pending, and equals the server after the ack', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-3);
    remote(server, -5);
    a.socket.toClient();

    expect([lifeOf(a.snapshot.state, 1), lifeOf(a.snapshot.state, 2)]).toEqual([37, 35]);
    expect(lifeOf(a.snapshot.confirmed, 1)).toBe(40);

    a.socket.deliver();

    expect(a.snapshot.pendingCount).toBe(0);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
    expect(canon(a.snapshot.confirmed)).toBe(canon(server.state));
  });

  it('takes the ack before the event without applying the change twice', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-3);
    a.socket.toServer();
    a.socket.down.reverse(); // ack first

    a.socket.toClient();
    expect(a.snapshot.pendingCount).toBe(1); // the ack alone confirms nothing
    expect(lifeOf(a.snapshot.state)).toBe(37);
    expect(lifeOf(a.snapshot.confirmed)).toBe(40);

    a.socket.toClient();
    expect(a.snapshot.pendingCount).toBe(0);
    expect(canon(a.snapshot.confirmed)).toBe(canon(server.state));
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it.each(['ack first', 'event first'])(
    'ends with the start time the server wrote (%s)',
    async (order) => {
      const server = new FakeServer(SETUP.slice(0, 2));
      const a = client(server);
      await a.join();
      a.engine.submit({
        type: 'game_started',
        payload: { first_seat: 1, started_at: '2000-01-01T00:00:00.000Z' },
      });
      a.socket.toServer();
      if (order === 'ack first') a.socket.down.reverse();

      a.socket.deliver();

      expect(a.snapshot.pendingCount).toBe(0);
      expect(a.snapshot.confirmed!.started_at).toBe(SERVER_STARTED_AT);
      expect(canon(a.snapshot.state)).toBe(canon(server.state));
    },
  );

  it('does not reconnect while acks keep running ahead of their events', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-1);
    a.socket.toServer();
    a.socket.down.reverse();
    a.socket.toClient(); // ack 1

    a.advance(4000);
    a.life(-1);
    a.socket.toServer(); // down: event 1, event 2, ack 2
    a.socket.down.splice(1, 0, ...a.socket.down.splice(2));
    a.socket.toClient(); // event 1
    a.socket.toClient(); // ack 2
    a.advance(4000);

    expect(a.sockets).toHaveLength(1);
    a.socket.deliver();
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('takes an older welcome on re-auth and the catch-up that repeats events', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    const older = server.state;
    remote(server, -1);
    remote(server, -2);
    a.socket.deliver();

    a.socket.handlers.onMessage({ type: 'auth_expired' });
    await tick();
    a.socket.up.length = 0; // answered by hand, with a snapshot from before both events
    a.socket.push({
      type: 'welcome',
      role: 'player',
      seat: 1,
      state: older,
      last_seq: older.last_seq,
    });
    for (const event of server.log.slice(SETUP.length)) server.broadcast(event);
    for (const event of server.log.slice(SETUP.length)) server.broadcast(event);
    a.socket.deliver();

    expect(a.sockets).toHaveLength(1);
    expect(canon(a.snapshot.confirmed)).toBe(canon(server.state));
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('refuses a revert of a seq that is not confirmed yet', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-3);
    const predicted = a.snapshot.state!.last_seq;

    expect(a.engine.submit({ type: 'event_reverted', payload: { target_seq: predicted } })).toEqual(
      {
        ok: false,
        code: 'not_revertible',
      },
    );
    expect(a.snapshot.pendingCount).toBe(1);
    expect(submits(a.socket)).toHaveLength(1);
  });

  it('buffers events that arrive out of order', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    remote(server, -1);
    remote(server, -2);
    a.socket.down.reverse();

    a.socket.toClient();
    expect(lifeOf(a.snapshot.state, 2)).toBe(40);
    a.socket.toClient();
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('reconnects for a new snapshot when a gap is not filled', async () => {
    const server = new FakeServer();
    server.sync = 'unsupported';
    const a = client(server);
    await a.join();
    remote(server, -1);
    a.socket.down.shift(); // lost
    remote(server, -2);
    a.socket.toClient();

    a.advance(5000);
    a.advance(500);
    await a.open();

    expect(a.sockets).toHaveLength(2);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it.each([1, 7, 42, 1234, 99991])(
    'two clients and 50 interleaved events converge on the server state (seed %i)',
    async (seed) => {
      const random = prng(seed);
      const server = new FakeServer();
      const clients = [client(server), client(server)];
      for (const c of clients) await c.join();

      let submitted = 0;
      const busy = () => clients.some((c) => c.socket.up.length || c.socket.down.length);
      while (submitted < 50 || busy()) {
        const c = clients[Math.floor(random() * 2)]!;
        const action = Math.floor(random() * 3);
        if (action === 0 && submitted < 50) {
          submitted += 1;
          const seat = 1 + Math.floor(random() * 2);
          const delta = 1 + Math.floor(random() * 3);
          const result =
            random() < 0.3
              ? c.engine.submit({ type: 'poison_changed', payload: { seat, delta: 1 } })
              : c.life(random() < 0.5 ? -delta : delta, seat);
          expect(result.ok).toBe(true);
        } else if (action === 1 && c.socket.up.length) c.socket.toServer();
        else if (action === 2 && c.socket.down.length) c.socket.toClient();
      }

      for (const c of clients) {
        expect(c.snapshot.pendingCount).toBe(0);
        expect(canon(c.snapshot.confirmed)).toBe(canon(server.state));
        expect(canon(c.snapshot.state)).toBe(canon(server.state));
        expect(c.sockets).toHaveLength(1);
      }
    },
  );

  it('drops a rejected event, rolls back and reports the code', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    server.forceReject = 'forbidden';
    const result = a.life(-3);
    expect(lifeOf(a.snapshot.state)).toBe(37);

    a.socket.deliver();

    expect(lifeOf(a.snapshot.state)).toBe(40);
    expect(a.snapshot.pendingCount).toBe(0);
    expect(a.rejections).toEqual([{ eventId: result.ok && result.eventId, code: 'forbidden' }]);
  });

  it('does not queue an event the displayed state refuses', async () => {
    const a = client(new FakeServer());
    await a.join();

    expect(a.life(-1, 7)).toEqual({ ok: false, code: 'unknown_seat' });
    expect(a.snapshot.pendingCount).toBe(0);
    expect(submits(a.socket)).toHaveLength(0);
  });

  it('is not ready before the first welcome', () => {
    const a = client(new FakeServer());
    a.engine.start();
    expect(a.life(-1)).toEqual({ ok: false, code: 'not_ready' });
  });

  it('sends an unacked event again after 5 s with the same event_id', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-3);
    a.socket.up.shift(); // lost

    a.advance(4999);
    expect(submits(a.socket)).toHaveLength(1);
    a.advance(1);
    const [first, second] = submits(a.socket);
    expect(second).toEqual(first);

    a.socket.deliver();
    a.advance(60_000);
    expect(submits(a.socket)).toHaveLength(2);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('resends pending events after a reconnect without applying them twice', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-3);
    a.socket.toServer(); // stored, but the reply is lost
    a.socket.drop();
    expect(a.snapshot.status).toBe('offline');
    a.life(-2);

    a.advance(500);
    await a.open();

    expect(a.snapshot.status).toBe('online');
    expect(a.snapshot.pendingCount).toBe(0);
    expect(server.log).toHaveLength(SETUP.length + 2);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('resolves a revert of an event it holds, and reconnects for an older one', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.life(-3);
    a.socket.deliver();
    const target = server.log.length;

    a.engine.submit({ type: 'event_reverted', payload: { target_seq: target } });
    expect(lifeOf(a.snapshot.state)).toBe(40);
    a.socket.deliver();
    expect(canon(a.snapshot.confirmed)).toBe(canon(server.state));

    const b = client(server);
    await b.join(); // its snapshot is past every event
    b.engine.submit({ type: 'event_reverted', payload: { target_seq: target + 1 } });
    b.socket.deliver(); // it cannot fold the broadcast over its snapshot
    b.advance(500);
    await b.open();

    expect(b.sockets).toHaveLength(2);
    expect(b.snapshot.pendingCount).toBe(0);
    expect(canon(b.snapshot.state)).toBe(canon(server.state));
  });

  it('answers ping, and refreshes the token on auth_expired before resending', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.socket.handlers.onMessage({ type: 'ping' });
    expect(a.socket.sent.at(-1)).toEqual({ type: 'pong' });

    a.socket.handlers.onMessage({ type: 'auth_expired' });
    a.life(-3);
    await tick();

    expect(a.getToken).toHaveBeenLastCalledWith({ refresh: true });
    expect(a.socket.sent.at(-1)).toEqual({ type: 'auth', token: 'fresh' });
    expect(submits(a.socket)).toHaveLength(0);
    a.socket.deliver();
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
    expect(a.snapshot.pendingCount).toBe(0);
  });

  it('refreshes the token after a 4401 close and backs off up to 10 s', async () => {
    const a = client(new FakeServer());
    await a.join();
    a.socket.drop(4401);
    a.advance(500);
    a.socket.handlers.onOpen();
    await tick();
    expect(a.getToken).toHaveBeenLastCalledWith({ refresh: true });

    for (const delay of [1000, 2000, 4000, 8000, 10000, 10000]) {
      a.socket.drop();
      const before = a.sockets.length;
      a.advance(delay - 1);
      expect(a.sockets).toHaveLength(before);
      a.advance(1);
      expect(a.sockets).toHaveLength(before + 1);
    }
  });

  it.each([4403, 4404])('stops for good on close code %i', async (code) => {
    const a = client(new FakeServer());
    await a.join();
    a.socket.drop(code);
    a.advance(60_000);

    expect(a.snapshot).toMatchObject({ status: 'closed', closeCode: code });
    expect(a.sockets).toHaveLength(1);
  });

  it('stops when the session is over', async () => {
    const a = client(new FakeServer());
    a.getToken.mockResolvedValueOnce(null);
    await a.join();
    expect(a.snapshot).toMatchObject({ status: 'closed', closeCode: 4401 });
  });

  it('starts from the snapshot, whatever the table looks like', async () => {
    const a = client(new FakeServer());
    await a.join();
    expect(a.snapshot.state!.seats).toHaveLength(seated(2).seats.length);
    expect(a.snapshot).toMatchObject({ status: 'online', role: 'player', seat: 1 });
  });
});

describe('reconnect and replay (S-6.3.6)', () => {
  /** A client that drops, misses `count` events and is about to reconnect. */
  async function dropped(count: number, sync: FakeServer['sync'] = 'replay') {
    const server = new FakeServer();
    server.sync = sync;
    const a = client(server);
    await a.join();
    a.socket.drop();
    for (let i = 0; i < count; i += 1) remote(server, i % 2 ? 1 : -1);
    return { server, a };
  }

  const back = async (a: ReturnType<typeof client>) => {
    a.advance(500);
    await a.open();
  };

  it('asks for the events after the last one held and applies them in order', async () => {
    const { server, a } = await dropped(15);
    const held = a.snapshot.confirmed!.last_seq;
    const seen: number[] = [];
    a.engine.subscribe(() => seen.push(a.snapshot.confirmed!.last_seq));

    await back(a);

    expect(a.socket.sent).toContainEqual({ type: 'sync', since: held });
    expect([...new Set(seen)]).toEqual(Array.from({ length: 16 }, (_, i) => held + i));
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
    expect(a.snapshot.status).toBe('online');
  });

  it('sends 50 offline actions after the replay, with their ids, applying none twice', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    const stored = a.life(-1); // stored by the server, but the reply is lost
    a.socket.toServer();
    a.socket.drop();
    const ids = [stored.ok && stored.eventId];
    for (let i = 1; i < 50; i += 1) {
      const result = a.life(i % 2 ? 1 : -1);
      ids.push(result.ok && result.eventId);
    }
    for (let i = 0; i < 3; i += 1) remote(server, -1);
    a.advance(500);
    a.socket.handlers.onOpen();
    await tick();
    a.socket.toServer(); // auth
    a.socket.toClient(); // welcome
    expect(submits(a.socket)).toHaveLength(0); // not before the replay

    a.socket.deliver();

    const sent = submits(a.socket).map((m) => (m.type === 'submit' ? m.event.event_id : ''));
    expect(sent).toEqual(ids.slice(1));
    expect(server.log).toHaveLength(SETUP.length + 3 + 50);
    expect(a.snapshot.pendingCount).toBe(0);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it.each(['unsupported', 'snapshot'] as const)(
    'takes the snapshot at once when sync is answered with it (%s)',
    async (sync) => {
      const { server, a } = await dropped(3, sync);
      await back(a);

      expect(a.snapshot.status).toBe('online');
      expect(canon(a.snapshot.confirmed)).toBe(canon(server.state));
    },
  );

  it('takes the snapshot when sync is never answered', async () => {
    const { server, a } = await dropped(3, 'silent');
    a.life(-2);
    await back(a);
    expect(a.snapshot.status).toBe('connecting');

    a.advance(5000);
    a.socket.deliver();

    expect(a.snapshot.status).toBe('online');
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('takes the snapshot without a sync when more than 500 events behind', async () => {
    const { server, a } = await dropped(501);
    await back(a);

    expect(a.socket.sent.filter((m) => m.type === 'sync')).toHaveLength(0);
    expect(canon(a.snapshot.confirmed)).toBe(canon(server.state));
  });

  it('asks for a gap on the open connection', async () => {
    const server = new FakeServer();
    server.sync = 'replay';
    const a = client(server);
    await a.join();
    remote(server, -1);
    a.socket.down.shift(); // lost
    remote(server, -2);

    a.socket.deliver();

    expect(a.sockets).toHaveLength(1);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('sends one sync for a gap of several events, and one more for the next gap', async () => {
    const server = new FakeServer();
    server.sync = 'replay';
    const a = client(server);
    await a.join();
    const syncs = () => a.socket.sent.filter((m) => m.type === 'sync');
    const lose = (count: number) => {
      for (let i = 0; i < count; i += 1) remote(server, -1);
      a.socket.down.length = 0;
      remote(server, -1);
      a.socket.deliver();
    };

    lose(10);

    expect(syncs()).toHaveLength(1);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));

    lose(3);

    expect(syncs()).toHaveLength(2);
    expect(a.sockets).toHaveLength(1);
    expect(canon(a.snapshot.state)).toBe(canon(server.state));
  });

  it('reconnects at once when the network is back, without waiting for the backoff', async () => {
    const a = client(new FakeServer());
    await a.join();
    a.engine.connectionLost();
    expect(a.snapshot.status).toBe('offline');

    a.engine.reconnect();
    await a.open();

    expect(a.sockets).toHaveLength(2);
    expect(a.snapshot.status).toBe('online');
    a.advance(20_000); // the cancelled retry opens nothing
    expect(a.sockets).toHaveLength(2);
  });

  it('drops a connection the server has stopped pinging', async () => {
    const a = client(new FakeServer());
    await a.join();
    a.advance(30_000);
    a.socket.handlers.onMessage({ type: 'ping' });
    a.advance(34_999);
    expect(a.snapshot.status).toBe('online');

    a.advance(1);

    expect(a.snapshot.status).toBe('offline');
  });
});

describe('history (S-6.6.3)', () => {
  const seqs = (a: ReturnType<typeof client>) => a.snapshot.history.map((e) => e.seq);
  const syncs = (a: ReturnType<typeof client>) => a.socket.sent.filter((m) => m.type === 'sync');

  it('reads the events from before joining, once, and keeps them current', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    expect(seqs(a)).toEqual([]);

    a.engine.loadHistory();
    a.socket.deliver();
    remote(server, -1);
    a.socket.deliver();

    expect(seqs(a)).toEqual([1, 2, 3, 4]);
    expect(syncs(a)).toEqual([{ type: 'sync', since: 0 }]);
  });

  it('holds no history after a snapshot until it reaches the last event again', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.engine.loadHistory();
    a.socket.deliver();
    a.life(-2);
    a.socket.toServer();
    a.socket.drop(); // stored, but neither the ack nor the event arrived
    server.sync = 'silent';
    a.advance(500);
    await a.open();
    server.sync = 'replay';

    a.advance(RESEND_AFTER_MS); // no replay came: the snapshot is taken

    expect(a.snapshot.confirmed!.last_seq).toBe(4);
    expect(a.snapshot.history).toEqual([]);
    a.socket.deliver();
    expect(a.snapshot.pendingCount).toBe(0);
    expect(seqs(a)).toEqual([1, 2, 3, 4]);
  });

  it('holds no history when more than 500 behind, then reads the latest again', async () => {
    const server = new FakeServer();
    const a = client(server);
    await a.join();
    a.engine.loadHistory();
    a.socket.deliver();
    a.socket.drop();
    for (let i = 0; i < SNAPSHOT_AFTER_EVENTS + 1; i += 1) remote(server, i % 2 ? 1 : -1);
    a.advance(500);
    a.socket.handlers.onOpen();
    await tick();
    a.socket.toServer();
    a.socket.toClient(); // the welcome, far ahead

    const last = server.log.length;
    expect(a.snapshot.confirmed!.last_seq).toBe(last);
    expect(a.snapshot.history).toEqual([]);
    a.socket.deliver();
    expect(seqs(a)).toHaveLength(HISTORY_EVENTS);
    expect(seqs(a).at(-1)).toBe(last);
  });

  it('reverts an event older than the welcome without reconnecting', async () => {
    const server = new FakeServer();
    const b = client(server);
    await b.join();
    remote(server, -5);
    b.socket.deliver();
    const a = client(server);
    await a.join();
    a.engine.loadHistory();
    a.socket.deliver();

    a.engine.submit({ type: 'event_reverted', payload: { target_seq: 4 } });
    expect(lifeOf(a.snapshot.state, 2)).toBe(40);
    a.socket.deliver();

    expect(a.snapshot.confirmed!.reverted).toEqual([4]);
    expect(a.sockets).toHaveLength(1);
  });
});
