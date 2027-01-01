/** A stored event in plain words (S-6.6.3), for the recent actions list. */

import type { EventEnvelope, EventPayloads, EventType, GameState } from './types';

const signed = (n: number) => (n > 0 ? `+${n}` : `−${-n}`);

type Describers = { [T in EventType]: (payload: EventPayloads[T]) => string };

export function describeEvent(
  event: EventEnvelope,
  state: GameState,
  history: readonly EventEnvelope[] = [],
): string {
  const seatOf = (id: number) => state.seats.find((s) => s.seat === id);
  const name = (id: number) => seatOf(id)?.name || `Seat ${id}`;
  const commander = (id: number, index: number) =>
    seatOf(id)?.commanders[index]?.name || (index > 0 ? `Commander ${index + 1}` : 'Commander');
  const pair = (source: number | null | undefined, target: number) =>
    source === null || source === undefined || source === target
      ? name(target)
      : `${name(source)} → ${name(target)}`;

  const describe: Describers = {
    game_created: () => 'Game created',
    settings_changed: () => 'Settings changed',
    seat_joined: (p) => `${p.name || `Seat ${p.seat}`} joined seat ${p.seat}`,
    seat_left: (p) => `Seat ${p.seat} was left`,
    seat_moved: (p) => `Seat ${p.from} moved to seat ${p.to}`,
    seat_claimed: (p) => `${name(p.seat)}: seat claimed`,
    deck_assigned: (p) => `${name(p.seat)} chose a deck`,
    commanders_set: (p) => `${name(p.seat)} set commanders`,
    control_mode_changed: () => 'Control mode changed',
    game_started: () => 'Game started',
    turn_passed: () => 'Turn passed',
    life_changed: (p) => `${pair(p.source_seat, p.seat)}: ${signed(p.delta)} life`,
    commander_damage: (p) =>
      `${name(p.source_seat)} → ${name(p.target_seat)}: ${p.amount} commander damage ` +
      `(${commander(p.source_seat, p.commander)})`,
    poison_changed: (p) => `${pair(p.source_seat, p.seat)}: ${signed(p.delta)} poison`,
    counter_changed: (p) => `${name(p.seat)}: ${signed(p.delta)} ${p.counter}`,
    commander_cast: (p) =>
      `${name(p.seat)}: ${p.delta > 0 ? 'cast' : 'took back a cast of'} ` +
      commander(p.seat, p.commander),
    monarch_set: (p) => `${name(p.seat)} became the monarch`,
    initiative_set: (p) => `${name(p.seat)} took the initiative`,
    drain: (p) => `${name(p.source_seat)} → ${name(p.target_seat)}: drain ${p.amount}`,
    group_drain: (p) =>
      `${name(p.source_seat)}: drain ${p.amount} from each opponent${p.gain ? ' and gain' : ''}`,
    player_conceded: (p) => `${name(p.seat)} conceded`,
    player_eliminated: (p) => `${name(p.seat)} was declared out`,
    player_revived: (p) => `${name(p.seat)} was brought back`,
    value_set: (p) => `${name(p.seat)}: ${p.field.replace('_', ' ')} set to ${p.value}`,
    game_end_requested: () => 'Game end requested',
    game_ended: () => 'Game ended',
    game_abandoned: () => 'Game abandoned',
    game_resumed: () => 'Game resumed',
    event_reverted: (p) => {
      const target = history.find((e) => e.seq === p.target_seq);
      return `Reverted: ${target ? describeEvent(target, state, history) : 'an earlier action'}`;
    },
  };
  const words = describe[event.type as EventType] as ((payload: unknown) => string) | undefined;
  return words ? words(event.payload) : 'Unknown action';
}
