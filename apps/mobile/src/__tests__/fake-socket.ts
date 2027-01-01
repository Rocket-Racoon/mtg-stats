// A scripted WebSocket and game states for the live-game tests (not a test file).
import { apply, initialState, type GameState, type LocalEvent } from '@mtg-stats/game-core';

export class FakeSocket {
  static instances: FakeSocket[] = [];
  readyState = 0;
  sent: Record<string, any>[] = []; // eslint-disable-line @typescript-eslint/no-explicit-any
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  constructor(readonly url: string) {
    FakeSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(JSON.parse(data));
  }

  close() {
    this.readyState = 3;
  }

  open() {
    this.readyState = 1;
    this.onopen?.();
  }

  receive(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }

  /** The events this client submitted. */
  get submitted() {
    return this.sent.filter((m) => m.type === 'submit').map((m) => m.event);
  }
}

export function installFakeSocket(): void {
  FakeSocket.instances = [];
  Object.defineProperty(globalThis, 'WebSocket', {
    configurable: true,
    writable: true,
    value: FakeSocket,
  });
}

const eventId = (seq: number) => `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`;

/** `state` after `events`, each of which must be accepted. */
export function after(state: GameState, ...events: LocalEvent[]): GameState {
  return events.reduce((current, { type, payload }) => {
    const result = apply(current, {
      event_id: eventId(current.last_seq + 1),
      game_id: current.game_id,
      seq: current.last_seq + 1,
      type,
      payload: payload as Record<string, unknown>,
      actor: { kind: 'system', player_id: null },
      on_behalf_of_seat: null,
      v: 1,
    });
    if (!result.ok) throw new Error(`${type}: ${result.error.code}`);
    return result.state;
  }, state);
}

export function lobby(names: string[]): GameState {
  return after(
    initialState('g1'),
    ...names.map((name, i): LocalEvent => ({
      type: 'seat_joined',
      payload: { seat: i + 1, player_id: `p${i + 1}`, name },
    })),
  );
}

export function started(names: string[]): GameState {
  return after(lobby(names), {
    type: 'game_started',
    payload: { first_seat: 1, started_at: '2027-01-01T00:00:00.000Z' },
  });
}

export function welcome(state: GameState, seat: number | null, role = 'player') {
  return { type: 'welcome', role, seat, state, last_seq: state.last_seq };
}
