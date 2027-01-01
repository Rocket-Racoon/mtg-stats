import type { WinCondition } from '@mtg-stats/game-core';
import { CONDITION_LABEL } from './ranking';

const OUTCOME = { win: 'Win', loss: 'Loss', draw: 'Draw' } as const;

/** Read-only results: the proposal the host is reviewing, or the saved ones. */
export function ResultList({
  result,
}: {
  result: {
    no_winner: boolean;
    /** Null or "" when there is none. */
    win_condition: string | null;
    win_condition_note: string;
    round_count: number;
    seats: {
      seat: number;
      name: string;
      placement: number;
      result: keyof typeof OUTCOME;
    }[];
  };
}) {
  const seats = [...result.seats].sort((a, b) => a.placement - b.placement || a.seat - b.seat);
  const winner = seats.find((s) => s.result === 'win');
  const condition = result.win_condition as WinCondition | '' | null;
  return (
    <>
      <p>
        {result.no_winner
          ? 'No winner (draw)'
          : `Winner: ${winner ? winner.name || `Seat ${winner.seat}` : 'not chosen'}`}
      </p>
      {condition && <p>Win condition: {CONDITION_LABEL[condition]}</p>}
      {result.win_condition_note && <p>Note: {result.win_condition_note}</p>}
      <p>Rounds: {result.round_count}</p>
      <ol className="placements" aria-label="Placements">
        {seats.map((s) => (
          <li key={s.seat}>
            <span className="placement-name">
              {s.placement}. {s.name || `Seat ${s.seat}`}
            </span>
            <span>{OUTCOME[s.result]}</span>
          </li>
        ))}
      </ol>
    </>
  );
}
