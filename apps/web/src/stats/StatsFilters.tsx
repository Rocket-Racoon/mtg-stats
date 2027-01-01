import type { Playgroup } from '@mtg-stats/api-client';
import { DateField } from '../ui/DateField';
import { RANGES, type View } from './view';

export function StatsFilters({
  view,
  playgroupId,
  playgroups,
  onChange,
}: {
  view: View;
  playgroupId: string;
  playgroups: readonly Playgroup[];
  /** Sets URL parameters; an empty value removes one. */
  onChange: (changes: Record<string, string>) => void;
}) {
  const known = playgroups.some((p) => p.id === playgroupId);
  return (
    <form
      className="history-filters"
      aria-label="Filter stats"
      onSubmit={(event) => {
        event.preventDefault();
      }}
    >
      <label className="field">
        Playgroup
        <select
          value={playgroupId}
          onChange={(event) => {
            onChange({ playgroup: event.target.value });
          }}
        >
          {playgroups.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
          {known ? null : <option value={playgroupId}>Selected playgroup</option>}
        </select>
      </label>
      <label className="field">
        Date range
        <select
          value={view.range}
          onChange={(event) => {
            const range = event.target.value;
            onChange({
              range: range === 'all' ? '' : range,
              ...(range === 'custom' ? {} : { from: '', to: '' }),
            });
          }}
        >
          {RANGES.map((r) => (
            <option key={r.id} value={r.id}>
              {r.label}
            </option>
          ))}
        </select>
      </label>
      {view.range === 'custom' ? (
        <>
          <DateField
            label="From"
            value={view.from}
            onCommit={(from) => {
              onChange({ from });
            }}
          />
          <DateField
            label="To"
            value={view.to}
            onCommit={(to) => {
              onChange({ to });
            }}
          />
        </>
      ) : null}
    </form>
  );
}
