import type { Seat } from '@mtg-stats/game-core';
import { MIN_SEATS } from '@mtg-stats/game-core';
import { useState } from 'react';
import { ConfirmDialog } from '../ui/ConfirmDialog';

/** A seat id, or `random` for the server to draw one. */
export type FirstPlayer = number | 'random';

/** The host's "Start" and its dialog: who goes first, and what is missing (S-6.2.6). */
export function StartGame({
  seats,
  starting,
  onStart,
}: {
  seats: readonly Seat[];
  /** Sent, and the stored event has not arrived yet. */
  starting: boolean;
  onStart: (first: FirstPlayer) => void;
}) {
  const [open, setOpen] = useState(false);
  // By player: a seat number is reused when someone leaves and another joins.
  const [choice, setChoice] = useState('random');
  const enough = seats.length >= MIN_SEATS;
  // A dialog closed for lack of players must not come back by itself.
  if (open && !enough) setOpen(false);
  const keyOf = (seat: Seat) => seat.player_id ?? `seat-${String(seat.seat)}`;
  // The chosen player may have left while the dialog was open.
  const chosen = seats.find((seat) => keyOf(seat) === choice);
  const noDeck = seats.filter((seat) => seat.deck_version_id === null);
  const options = [
    { value: 'random', label: 'Random' },
    ...seats.map((seat) => ({ value: keyOf(seat), label: seat.name })),
  ];

  if (starting) return <p role="status">Starting the game…</p>;
  return (
    <div>
      <button
        type="button"
        disabled={!enough}
        aria-describedby={enough ? undefined : 'start-needs-players'}
        onClick={() => {
          setChoice('random');
          setOpen(true);
        }}
      >
        Start game
      </button>
      {enough ? null : <p id="start-needs-players">Need at least {MIN_SEATS} players</p>}
      {open && enough ? (
        <ConfirmDialog
          title="Start the game?"
          confirmLabel="Start"
          onConfirm={() => {
            setOpen(false);
            onStart(chosen?.seat ?? 'random');
          }}
          onCancel={() => {
            setOpen(false);
          }}
        >
          <fieldset>
            <legend>First player</legend>
            {options.map(({ value, label }) => (
              <label key={value} className="choice">
                <input
                  type="radio"
                  name="first_player"
                  checked={(chosen ? choice : 'random') === value}
                  onChange={() => {
                    setChoice(value);
                  }}
                />
                {label}
              </label>
            ))}
          </fieldset>
          {noDeck.length > 0 ? (
            <>
              <p>You can start anyway:</p>
              <ul aria-label="Warnings">
                {noDeck.map((seat) => (
                  <li key={seat.seat}>{seat.name} has no deck</li>
                ))}
              </ul>
            </>
          ) : null}
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
