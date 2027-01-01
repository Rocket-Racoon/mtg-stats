import { DndContext, DragOverlay, type Active, type DragEndEvent } from '@dnd-kit/core';
import {
  canChangeLife,
  canConcede,
  canDealFrom,
  type GameState,
  type RoomRole,
} from '@mtg-stats/game-core';
import { useState } from 'react';
import { describeChanges } from './announce';
import type { DamageRequest } from './DamageDialog';
import { collisionDetection, useTableSensors, type DragData, type SeatDropData } from './drag';
import { SeatDrop } from './SeatDrop';
import { SeatPanel } from './SeatPanel';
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
}) {
  const seats = seatsInOrder(state);
  const slots = seatSlots(seats.length);
  const sensors = useTableSensors();
  const [dragged, setDragged] = useState<DragData | null>(null);

  const nameOf = (id: number) => {
    const seat = state.seats.find((s) => s.seat === id);
    return seat ? seatName(seat) : `Seat ${id}`;
  };
  const what = (drag: DragData) => {
    const seat = state.seats.find((s) => s.seat === drag.seat);
    return drag.type === 'commander' && seat
      ? `commander damage from ${commanderName(seat, drag.commander)}`
      : `damage from ${nameOf(drag.seat)}`;
  };
  const picked = (active: Active) => what(active.data.current as DragData);
  const target = (data: unknown) => nameOf((data as SeatDropData).seat);

  const onDragEnd = ({ active, over, activatorEvent }: DragEndEvent) => {
    setDragged(null);
    const drag = active.data.current as DragData;
    if (!over) return;
    const { seat } = over.data.current as SeatDropData;
    const opener = activatorEvent.target instanceof HTMLElement ? activatorEvent.target : null;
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
      <ol className="table-seats" aria-label="Seats">
        {seats.map((seat, i) => (
          <SeatDrop
            key={seat.seat}
            data={{ seat: seat.seat, eliminated: seat.elimination_reason !== null }}
            style={{
              gridColumn: `${slots[i]?.column} / span ${SEAT_SPAN}`,
              gridRow: `${slots[i]?.row} / span ${SEAT_SPAN}`,
            }}
          >
            <SeatPanel
              state={state}
              seat={seat}
              isMine={mySeat === seat.seat}
              canChange={canChangeLife(state, role, mySeat, seat.seat)}
              onLifeChange={onLifeChange}
              onConcede={canConcede(state, role, mySeat, seat.seat) ? onConcede : undefined}
              onDeal={canDealFrom(state, role, mySeat, seat.seat) ? onDeal : undefined}
            />
          </SeatDrop>
        ))}
      </ol>
      {/* The dragged item follows the pointer here, outside the panels that clip it. */}
      <DragOverlay dropAnimation={null}>
        {dragged && <span className="drag-preview">{what(dragged)}</span>}
      </DragOverlay>
    </DndContext>
  );
}
