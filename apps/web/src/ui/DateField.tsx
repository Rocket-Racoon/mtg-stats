import { useState } from 'react';
import { isDate } from './dates';

/**
 * A date input with its own draft: typing passes through empty and half-typed values, which must
 * not reset the field. A complete date is applied at once; anything else when focus leaves.
 */
export function DateField({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: string;
  onCommit: (value: string) => void;
}) {
  const [draft, setDraft] = useState(value);
  const [applied, setApplied] = useState(value);
  // The URL changed from outside (back, a link, "Clear filters").
  if (value !== applied) {
    setApplied(value);
    setDraft(value);
  }
  return (
    <label className="field">
      {label}
      <input
        type="date"
        min="1970-01-01"
        max="9998-12-31"
        value={draft}
        onChange={(event) => {
          const next = event.target.value;
          setDraft(next);
          if (isDate(next)) onCommit(next);
        }}
        onBlur={() => {
          const next = isDate(draft) ? draft : '';
          // A redundant update here is replayed after "Clear filters" and restores the old date.
          if (next !== draft) setDraft(next);
          if (next !== value) onCommit(next);
        }}
      />
    </label>
  );
}
