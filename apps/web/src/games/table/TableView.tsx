import { canChangeLife, canConcede, type GameState, type RoomRole } from '@mtg-stats/game-core';
import { useState } from 'react';
import { describeChanges } from './announce';
import { SeatPanel } from './SeatPanel';
import { seatsInOrder } from './seat-info';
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
}: {
  state: GameState;
  mySeat: number | null;
  /** Null once no change can be sent any more. */
  role: RoomRole | null;
  onLifeChange: (seat: number, delta: number) => void;
  /** The own seat's menu chose "Concede"; `opener` takes the focus back on cancel. */
  onConcede: (seat: number, opener: HTMLElement | null) => void;
}) {
  const seats = seatsInOrder(state);
  const slots = seatSlots(seats.length);
  if (seats.length === 0) return <p>No one is seated yet.</p>;
  return (
    <ol className="table-seats" aria-label="Seats">
      {seats.map((seat, i) => (
        <li
          key={seat.seat}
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
          />
        </li>
      ))}
    </ol>
  );
}
