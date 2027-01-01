import { WIN_CONDITIONS, type WinCondition } from '@mtg-stats/game-core';
import type { ReactNode } from 'react';
import { CONDITION_LABEL } from './ranking';

export function EditedMark({ show }: { show: boolean }) {
  return show ? <span className="edited-mark">edited</span> : null;
}

/** The D5 win condition and its note. There is no "draw" here: a draw is "No winner" (X1). */
export function ConditionFields({
  condition,
  note,
  onCondition,
  onNote,
  conditionMark,
  noteMark,
}: {
  condition: WinCondition | null;
  note: string;
  onCondition: (condition: WinCondition | null) => void;
  onNote: (note: string) => void;
  conditionMark?: ReactNode;
  noteMark?: ReactNode;
}) {
  return (
    <>
      <div className="result-field">
        <label>
          Win condition{' '}
          <select
            value={condition ?? ''}
            onChange={(e) => onCondition((e.target.value || null) as WinCondition | null)}
          >
            <option value="">Choose…</option>
            {WIN_CONDITIONS.map((code) => (
              <option key={code} value={code}>
                {CONDITION_LABEL[code]}
              </option>
            ))}
          </select>
        </label>{' '}
        {conditionMark}
      </div>
      <div className="result-field">
        <label>
          {condition === 'other' ? 'Note (required)' : 'Note (optional)'}{' '}
          <input
            type="text"
            maxLength={200}
            value={note}
            required={condition === 'other'}
            onChange={(e) => onNote(e.target.value)}
          />
        </label>{' '}
        {noteMark}
      </div>
    </>
  );
}
