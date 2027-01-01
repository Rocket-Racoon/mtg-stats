import type { GameSummary } from '@mtg-stats/api-client';
import type { EventPayloads } from '@mtg-stats/game-core';
import { useState } from 'react';
import { ConditionFields, EditedMark } from './ConditionFields';
import { PlacementList } from './PlacementList';
import {
  MAX_ROUNDS,
  draftOf,
  makeWinner,
  placementOf,
  problems,
  soleFirst,
  toSummary,
  type Draft,
} from './ranking';

/** The host's review of the proposed results (S-6.7.3). */
export function ReviewResults({
  summary,
  saving,
  onConfirm,
}: {
  summary: GameSummary;
  /** The confirmation is sent and not yet stored. */
  saving: boolean;
  onConfirm: (summary: EventPayloads['game_ended']['summary']) => void;
}) {
  const proposed = draftOf(summary);
  const basis = JSON.stringify(proposed);
  // Edits belong to the proposal they started from: when the game changes it, they are dropped.
  const [edit, setEdit] = useState<{ basis: string; draft: Draft } | null>(null);
  const draft = edit?.basis === basis ? edit.draft : proposed;
  const dropped = edit !== null && edit.basis !== basis;
  const change = (part: Partial<Draft>) => setEdit({ basis, draft: { ...draft, ...part } });

  const names = (seat: number) =>
    summary.seats.find((s) => s.seat === seat)?.name || `Seat ${seat}`;
  const winner = draft.noWinner ? null : soleFirst(draft.rows);
  const proposedWinner = proposed.noWinner ? null : soleFirst(proposed.rows);
  const wrong = problems(draft);
  const blocked = saving || wrong.length > 0;

  return (
    <form
      aria-label="Review results"
      noValidate
      // Confirming ends the game for good, so Enter in a field must never do it.
      onSubmit={(e) => e.preventDefault()}
    >
      {dropped && (
        <p role="status">
          The game changed, so the results were filled in again. Check your edits.
        </p>
      )}
      <div className="result-field">
        <label>
          <input
            type="checkbox"
            checked={draft.noWinner}
            onChange={(e) =>
              change(
                e.target.checked
                  ? { noWinner: true, winCondition: null, note: '' }
                  : { noWinner: false },
              )
            }
          />{' '}
          No winner (draw)
        </label>{' '}
        <EditedMark show={draft.noWinner !== proposed.noWinner} />
      </div>
      {!draft.noWinner && (
        <>
          <div className="result-field">
            <label>
              Winner{' '}
              <select
                value={winner ?? ''}
                onChange={(e) => {
                  if (e.target.value) {
                    change({ rows: makeWinner(draft.rows, Number(e.target.value)) });
                  }
                }}
              >
                <option value="">Choose…</option>
                {summary.seats.map((s) => (
                  <option key={s.seat} value={s.seat}>
                    {names(s.seat)}
                  </option>
                ))}
              </select>
            </label>{' '}
            <EditedMark show={winner !== proposedWinner} />
          </div>
          <ConditionFields
            condition={draft.winCondition}
            note={draft.note}
            onCondition={(winCondition) => change({ winCondition })}
            onNote={(note) => change({ note })}
            conditionMark={<EditedMark show={draft.winCondition !== proposed.winCondition} />}
            noteMark={<EditedMark show={draft.note !== proposed.note} />}
          />
        </>
      )}
      <div className="result-field">
        <label>
          Turn count (rounds){' '}
          <input
            type="number"
            min={1}
            max={MAX_ROUNDS}
            step={1}
            inputMode="numeric"
            value={draft.rounds}
            onChange={(e) => change({ rounds: e.target.value })}
          />
        </label>{' '}
        <EditedMark show={draft.rounds !== proposed.rounds} />
      </div>
      <h4>Placements</h4>
      <PlacementList
        rows={draft.rows}
        names={names}
        edited={(seat) => placementOf(draft.rows, seat) !== placementOf(proposed.rows, seat)}
        onChange={(rows) => change({ rows })}
      />
      <div id="result-problems" aria-live="polite">
        {wrong.map((problem) => (
          <p key={problem} className="form-error">
            {problem}
          </p>
        ))}
      </div>
      <button
        type="button"
        className="confirm-results"
        aria-disabled={blocked}
        aria-describedby="result-problems"
        onClick={() => {
          if (!blocked) onConfirm(toSummary(draft));
        }}
      >
        {saving ? 'Saving…' : 'Confirm'}
      </button>
    </form>
  );
}
