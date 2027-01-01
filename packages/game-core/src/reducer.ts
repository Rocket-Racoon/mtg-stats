import { CanonicalJsonError, canonicalJson } from './canonical-json';
import { commanderDamage } from './commander-damage';
import { commanderCast, counterChanged, poisonChanged } from './counters';
import { drain } from './drain';
import type { Handler } from './handler-utils';
import { gameEndRequested } from './end-request';
import { gameEnded } from './game-ended';
import { groupDrain } from './group-drain';
import { initiativeSet, monarchSet } from './holders';
import { lifeChanged, playerConceded, playerEliminated } from './life';
import {
  commandersSet,
  deckAssigned,
  gameCreated,
  gameStarted,
  seatJoined,
  seatLeft,
  seatMoved,
  settingsChanged,
  turnPassed,
} from './lobby';
import { eventReverted, excludedSeqs, revertError } from './reverts';
import { hasLoneSurrogate } from './unicode';
import { EVENT_TYPES, MAX_SEATS, SUPPORTED_VERSIONS } from './types';
import type {
  ApplyResult,
  EventEnvelope,
  EventType,
  GameState,
  ReducerError,
  ReducerErrorCode,
} from './types';

/*
 * Purity rule (CONTRACT.md section 7): nothing in this file, or any other non-test file of
 * this package, may read a clock, randomness or I/O. `purity.test.ts` enforces it.
 */

const fail = (code: ReducerErrorCode): { ok: false; error: ReducerError } => ({
  ok: false,
  error: { code },
});

/** Handlers not yet specified record the event and change nothing else; later stories replace them one by one. */
const noop: Handler = (state, _event, seq) => ({ ok: true, state: { ...state, last_seq: seq } });

const HANDLERS: Readonly<Record<EventType, Handler>> = {
  ...(Object.fromEntries(EVENT_TYPES.map((type) => [type, noop])) as Record<EventType, Handler>),
  game_created: gameCreated,
  settings_changed: settingsChanged,
  seat_joined: seatJoined,
  seat_left: seatLeft,
  seat_moved: seatMoved,
  deck_assigned: deckAssigned,
  commanders_set: commandersSet,
  game_started: gameStarted,
  turn_passed: turnPassed,
  life_changed: lifeChanged,
  commander_damage: commanderDamage,
  poison_changed: poisonChanged,
  counter_changed: counterChanged,
  commander_cast: commanderCast,
  monarch_set: monarchSet,
  initiative_set: initiativeSet,
  drain,
  group_drain: groupDrain,
  game_end_requested: gameEndRequested,
  game_ended: gameEnded,
  player_conceded: playerConceded,
  player_eliminated: playerEliminated,
  event_reverted: eventReverted,
};

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function isInt(v: unknown): v is number {
  return typeof v === 'number' && Number.isSafeInteger(v);
}

const ENVELOPE_KEYS: ReadonlySet<string> = new Set([
  'event_id',
  'game_id',
  'seq',
  'type',
  'payload',
  'actor',
  'on_behalf_of_seat',
  'ts',
  'v',
]);

function isActorValid(actor: unknown): boolean {
  if (!isRecord(actor)) return false;
  const keys = Object.keys(actor);
  if (keys.length !== 2 || !('kind' in actor) || !('player_id' in actor)) return false;
  if (actor.kind === 'player') {
    return (
      typeof actor.player_id === 'string' &&
      actor.player_id !== '' &&
      !hasLoneSurrogate(actor.player_id)
    );
  }
  return actor.kind === 'system' && actor.player_id === null;
}

function isCanonicalValue(value: unknown): boolean {
  try {
    canonicalJson(value);
    return true;
  } catch (e) {
    if (e instanceof CanonicalJsonError) return false;
    throw e;
  }
}

function isEnvelopeValid(e: Record<string, unknown>): boolean {
  if (Object.keys(e).some((key) => !ENVELOPE_KEYS.has(key))) return false;
  if (typeof e.event_id !== 'string' || !UUID_V4.test(e.event_id)) return false;
  if (typeof e.game_id !== 'string' || e.game_id === '' || hasLoneSurrogate(e.game_id)) {
    return false;
  }
  if (e.seq !== undefined && (!isInt(e.seq) || e.seq < 1)) return false;
  if (e.ts !== undefined && (typeof e.ts !== 'string' || hasLoneSurrogate(e.ts))) return false;
  if (!isRecord(e.payload)) return false;
  if (!isActorValid(e.actor)) return false;
  const seat = e.on_behalf_of_seat;
  return seat === null || (isInt(seat) && seat >= 1 && seat <= MAX_SEATS);
}

function isEventType(type: string): type is EventType {
  return (EVENT_TYPES as readonly string[]).includes(type);
}

/** Steps 1 to 7 of section 6.2: the type and the seq it is applied as, or the rejection. */
function validate(
  state: GameState,
  event: EventEnvelope,
): ReducerError | { type: EventType; seq: number } {
  const raw: unknown = event;
  if (!isRecord(raw) || !isInt(raw.v)) return { code: 'invalid_event' };
  if (!SUPPORTED_VERSIONS.includes(raw.v)) return { code: 'unsupported_version' };
  if (typeof raw.type !== 'string') return { code: 'invalid_event' };
  if (!isEventType(raw.type)) return { code: 'unknown_event_type' };
  if (!isEnvelopeValid(raw)) return { code: 'invalid_event' };
  if (!isCanonicalValue(raw.payload)) return { code: 'invalid_payload' };
  if (raw.game_id !== state.game_id) return { code: 'game_mismatch' };
  const expected = state.last_seq + 1;
  const seq = typeof raw.seq === 'number' ? raw.seq : expected;
  if (seq !== expected) return { code: 'out_of_order' };
  return { type: raw.type, seq };
}

/**
 * Apply one event to a state. Pure: never mutates `state` or `event`, never reads a clock,
 * randomness or I/O. A rejected event returns an error and the caller keeps the old state.
 *
 * Check order (CONTRACT.md section 6.2): `v`, `type`, envelope shape, payload is canonical,
 * `game_id`, `seq`, handler.
 * An event without `seq` is an optimistic (not yet acked) event and is applied as `last_seq + 1`.
 * A valid `event_reverted` needs the log, so it is rejected here and resolved by `replay`.
 */
export function apply(state: GameState, event: EventEnvelope): ApplyResult {
  const checked = validate(state, event);
  return 'code' in checked ? fail(checked.code) : HANDLERS[checked.type](state, event, checked.seq);
}

/** Alias that matches the name used in docs/architecture.md. */
export const reduce = apply;

export type ReplayResult =
  { ok: true; state: GameState } | { ok: false; index: number; error: ReducerError };

/**
 * A fold over a log that resolves reverts (section 6.5). `checkpoints[i]` is the state after
 * `log[i]`, so a revert refolds only from the earliest seq whose exclusion it changes.
 */
class Fold {
  state: GameState;
  /** The events, with seqs from `initial.last_seq + 1`. */
  private readonly log: { event: EventEnvelope; type: EventType }[] = [];
  private checkpoints: GameState[] = [];
  private readonly types = new Map<number, string>();
  private readonly reverts = new Map<number, number>();
  private excluded = new Set<number>();
  private readonly initial: GameState;

  constructor(initial: GameState) {
    this.initial = initial;
    this.state = initial;
  }

  push(event: EventEnvelope): ReducerError | null {
    const checked = validate(this.state, event);
    if ('code' in checked) return checked;
    const { type, seq } = checked;
    if (type === 'event_reverted') {
      const code = revertError(this.state, event.payload, seq, this.types);
      if (code !== null) return { code };
      this.log.push({ event, type });
      this.types.set(seq, type);
      this.reverts.set(seq, (event.payload as { target_seq: number }).target_seq);
      this.refold();
      return null;
    }
    const result = HANDLERS[type](this.state, event, seq);
    if (!result.ok) return result.error;
    this.log.push({ event, type });
    this.types.set(seq, type);
    this.state = result.state;
    this.checkpoints.push(result.state);
    return null;
  }

  /** Rebuild the state without the excluded events; one no longer valid is voided. */
  private refold(): void {
    const excluded = excludedSeqs(this.reverts);
    const changed = [...excluded, ...this.excluded].filter(
      (seq) => excluded.has(seq) !== this.excluded.has(seq),
    );
    const base = this.initial.last_seq;
    const start = Math.min(...changed) - base - 1;
    this.excluded = excluded;
    let state = start > 0 ? this.checkpoints[start - 1]! : this.initial;
    this.checkpoints = this.checkpoints.slice(0, start);
    for (let index = start; index < this.log.length; index++) {
      const { event, type } = this.log[index]!;
      const seq = base + index + 1;
      if (excluded.has(seq) || type === 'event_reverted') {
        state = { ...state, last_seq: seq };
      } else {
        const result = apply({ ...state, last_seq: seq - 1 }, event);
        state = result.ok
          ? result.state
          : { ...state, last_seq: seq, voided: [...state.voided, seq] };
      }
      this.checkpoints.push(state);
    }
    const reverted = [...new Set([...this.initial.reverted, ...excluded])].sort((a, b) => a - b);
    this.state = { ...state, reverted };
    this.checkpoints[this.checkpoints.length - 1] = this.state;
  }
}

/**
 * Fold events over a state, resolving reverts; stops at the first rejected event and reports its
 * index. `initial` is normally `initialState` and `events` the whole log: a revert can only target
 * an event of `events`.
 */
export function replay(initial: GameState, events: readonly EventEnvelope[]): ReplayResult {
  const fold = new Fold(initial);
  for (let index = 0; index < events.length; index++) {
    const error = fold.push(events[index]!);
    if (error !== null) return { ok: false, index, error };
  }
  return { ok: true, state: fold.state };
}
