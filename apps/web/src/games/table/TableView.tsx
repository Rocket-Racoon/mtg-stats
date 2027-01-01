import { DndContext, DragOverlay, type Active, type DragEndEvent } from '@dnd-kit/core';
import {
  canChangeLife,
  canConcede,
  canDealFrom,
  type GameState,
  type LocalEvent,
  type RoomRole,
} from '@mtg-stats/game-core';
import { useState } from 'react';
import { describeChanges } from './announce';
import { damageTargets, type DamageRequest } from './DamageDialog';
import { collisionDetection, useTableSensors, type DragData, type DropData } from './drag';
import { GroupDrop } from './GroupDrop';
import { SeatDrop } from './SeatDrop';
import { SeatPanel } from './SeatPanel';
import { TOKENS, TokenView } from './TokenView';
import { commanderName, seatName, seatsInOrder } from './seat-info';
import { SEAT_SPAN, seatSlots } from './seat-slots';

/**
 * The polite live region. It announces committed (server-confirmed) changes only, so an optimistic
 * change that is later rejected is never read out.
 */
export function TableAnnouncer({ confirmed }: { confirmed: GameState | null }) {
  const [previous, setPrevious] = useState(confirmed);
  const [message, setMessage] = useState('');
  if (confirmed !== previous) {
    setPrevious(confirmed);
    const changes = previous && confirmed ? describeChanges(previous, confirmed) : '';
    if (changes) setMessage(changes);
  }
  return (
    <div className="visually-hidden" aria-live="polite" aria-atomic="true">
      {message}
    </div>
  );
}

/** The seats around the table; a vertical list in seat order below 768px (table.css). */
export function TableView({
  state,
  mySeat,
  role,
  onLifeChange,
  onConcede,
  onDeal,
  onDrain,
  onSend,
}: {
  state: GameState;
  mySeat: number | null;
  /** Null once no change can be sent any more. */
  role: RoomRole | null;
  onLifeChange: (seat: number, delta: number) => void;
  /** The own seat's menu chose "Concede"; `opener` takes the focus back on cancel. */
  onConcede: (seat: number, opener: HTMLElement | null) => void;
  /** Damage was started from a seat, by a drag or from its menu. */
  onDeal: (request: DamageRequest, opener: HTMLElement | null) => void;
  /** "Each opponent loses" was started from a seat, by a drag or from its menu. */
  onDrain: (source: number, opener: HTMLElement | null) => void;
  /** Counters, commander casts, the monarch and the initiative (S-6.4.5). */
  onSend: (event: LocalEvent) => void;
}) {
  const seats = seatsInOrder(state);
  const slots = seatSlots(seats.length);
  const sensors = useTableSensors();
  const [dragged, setDragged] = useState<DragData | null>(null);

  const nameOf = (id: number) => {
    const seat = state.seats.find((s) => s.seat === id);
    return seat ? seatName(seat) : `Seat ${id}`;
  };
  const canTake = (seat: number) => canChangeLife(state, role, mySeat, seat);
  const canMoveTokens = seats.some((s) => canTake(s.seat));
  const canDeal = (seat: number) => canDealFrom(state, role, mySeat, seat);
  const drainers = seats
    .map((s) => s.seat)
    .filter((seat) => canDeal(seat) && damageTargets(state, seat).length > 0);
  const what = (drag: DragData) => {
    if (drag.type === 'token') return `the ${drag.token}`;
    const seat = state.seats.find((s) => s.seat === drag.seat);
    return drag.type === 'commander' && seat
      ? `commander damage from ${commanderName(seat, drag.commander)}`
      : `damage from ${nameOf(drag.seat)}`;
  };
  const picked = (active: Active) => what(active.data.current as DragData);
  const target = (data: unknown) => {
    const drop = data as DropData;
    return 'sources' in drop ? 'Each opponent' : nameOf(drop.seat);
  };

  const onDragEnd = ({ active, over, activatorEvent }: DragEndEvent) => {
    setDragged(null);
    const drag = active.data.current as DragData;
    if (!over) return;
    const drop = over.data.current as DropData;
    const opener = activatorEvent.target instanceof HTMLElement ? activatorEvent.target : null;
    if ('sources' in drop) {
      if (drag.type === 'life') onDrain(drag.seat, opener);
      return;
    }
    const { seat } = drop;
    if (drag.type === 'token') {
      onSend({ type: `${drag.token}_set`, payload: { seat } });
      return;
    }
    onDeal(
      drag.type === 'commander'
        ? {
            source: drag.seat,
            commander: drag.commander,
            target: seat,
            kinds: ['commander', 'damage', 'drain'],
          }
        : { source: drag.seat, commander: 0, target: seat, kinds: ['damage', 'drain'] },
      opener,
    );
  };

  if (seats.length === 0) return <p>No one is seated yet.</p>;
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={collisionDetection}
      onDragStart={({ active }) => setDragged(active.data.current as DragData)}
      onDragCancel={() => setDragged(null)}
      onDragEnd={onDragEnd}
      accessibility={{
        screenReaderInstructions: {
          draggable:
            'Press space to pick up, the arrow keys to choose a seat, space to drop, ' +
            'or escape to cancel.',
        },
        announcements: {
          onDragStart: ({ active }) => `Picked up ${picked(active)}.`,
          onDragOver: ({ over }) => (over ? `Over ${target(over.data.current)}.` : undefined),
          onDragEnd: ({ active, over }) =>
            over
              ? `Dropped ${picked(active)} on ${target(over.data.current)}.`
              : `Dropped ${picked(active)}. Nothing changed.`,
          onDragCancel: ({ active }) => `Cancelled ${picked(active)}.`,
        },
      }}
    >
      {/* Always there, with its height, so that taking a token does not move the seats. */}
      <div className="token-tray">
        {canMoveTokens &&
          TOKENS.map(
            ({ token }) =>
              state[token] === null && (
                <TokenView key={token} token={token} holder={null} movable />
              ),
          )}
      </div>
      <div className="table-middle">
        <ol className="table-seats" aria-label="Seats">
          {seats.map((seat, i) => (
            <SeatDrop
              key={seat.seat}
              data={{
                seat: seat.seat,
                eliminated: seat.elimination_reason !== null,
                canTake: canTake(seat.seat),
              }}
              style={{
                gridColumn: `${slots[i]?.column} / span ${SEAT_SPAN}`,
                gridRow: `${slots[i]?.row} / span ${SEAT_SPAN}`,
              }}
            >
              <SeatPanel
                state={state}
                seat={seat}
                isMine={mySeat === seat.seat}
                canChange={canTake(seat.seat)}
                canMoveTokens={canMoveTokens}
                onSend={onSend}
                onLifeChange={onLifeChange}
                onConcede={canConcede(state, role, mySeat, seat.seat) ? onConcede : undefined}
                onDeal={canDeal(seat.seat) ? onDeal : undefined}
                onDrain={drainers.includes(seat.seat) ? onDrain : undefined}
              />
            </SeatDrop>
          ))}
        </ol>
        {/* After the seats, so that the arrow keys reach them first. Its slot is always there. */}
        <div className="group-slot">{drainers.length > 0 && <GroupDrop sources={drainers} />}</div>
      </div>
      {/* The dragged item follows the pointer here, outside the panels that clip it. */}
      <DragOverlay dropAnimation={null}>
        {dragged && <span className="drag-preview">{what(dragged)}</span>}
      </DragOverlay>
    </DndContext>
  );
}
