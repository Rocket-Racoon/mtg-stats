import type { EventPayloads, GameState, WinCondition } from '@mtg-stats/game-core';
import { useRef, useState } from 'react';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { seatName, seatsInOrder } from '../table/seat-info';
import { ConditionFields } from './ConditionFields';

/** The host's "End game" (S-6.7.1): a winner with a D5 win condition, or "No winner (draw)". */
export function EndGameDialog({
  state,
  onSubmit,
  onCancel,
}: {
  state: GameState;
  onSubmit: (payload: EventPayloads['game_end_requested']) => void;
  onCancel: () => void;
}) {
  const winnerRef = useRef<HTMLSelectElement>(null);
  const [draw, setDraw] = useState(false);
  const [winner, setWinner] = useState('');
  const [condition, setCondition] = useState<WinCondition | null>(null);
  const [note, setNote] = useState('');
  const standing = seatsInOrder(state).filter((s) => s.elimination_reason === null);
  const winnerSeat = standing.find((s) => String(s.seat) === winner)?.seat;
  const ready =
    draw ||
    (winnerSeat !== undefined && condition !== null && (condition !== 'other' || !!note.trim()));
  return (
    <ConfirmDialog
      title="End game"
      confirmLabel="End game"
      initialFocusRef={winnerRef}
      pending={!ready}
      onCancel={onCancel}
      onConfirm={() => {
        if (draw) onSubmit({ no_winner: true });
        else {
          onSubmit({
            winner_seat: winnerSeat!,
            win_condition: condition,
            win_condition_note: note.trim(),
          });
        }
      }}
    >
      <div className="result-field">
        <label>
          <input type="checkbox" checked={draw} onChange={(e) => setDraw(e.target.checked)} /> No
          winner (draw)
        </label>
      </div>
      {!draw && (
        <>
          <div className="result-field">
            <label>
              Winner{' '}
              <select ref={winnerRef} value={winner} onChange={(e) => setWinner(e.target.value)}>
                <option value="">Choose…</option>
                {standing.map((s) => (
                  <option key={s.seat} value={s.seat}>
                    {seatName(s)}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <ConditionFields
            condition={condition}
            note={note}
            onCondition={setCondition}
            onNote={setNote}
          />
        </>
      )}
      {!ready && (
        <p>
          Choose a winner and a win condition, or &quot;No winner (draw)&quot;. &quot;Other&quot;
          also needs a note.
        </p>
      )}
    </ConfirmDialog>
  );
}
