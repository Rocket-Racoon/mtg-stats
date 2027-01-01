import type { GameHistoryFilters, GameHistoryItem, PlaygroupPlayer } from '@mtg-stats/api-client';
import { useState } from 'react';
import { FILTER_NAMES, isDate, type FilterName } from './filters';

type Options = Map<string, string>;

/**
 * The choices of the three pickers. There is no deck list or card search endpoint yet, so decks
 * and commanders (and former players) come from the games loaded so far.
 */
function optionsOf(games: readonly GameHistoryItem[], roster: readonly PlaygroupPlayer[]) {
  const players: Options = new Map(roster.map((p) => [p.id, p.display_name]));
  const decks: Options = new Map();
  const commanders: Options = new Map();
  for (const seat of games.flatMap((game) => game.seats)) {
    if (seat.player.player_id) players.set(seat.player.player_id, seat.player.display_name);
    if (seat.deck) decks.set(seat.deck.deck_id, seat.deck.name);
    for (const { card_id, name } of seat.commanders) {
      if (card_id) commanders.set(card_id, name);
    }
  }
  return { players, decks, commanders };
}

function Picker({
  label,
  any,
  value,
  options,
  onChange,
}: {
  label: string;
  any: string;
  value: string;
  options: Options;
  onChange: (value: string) => void;
}) {
  const sorted = [...options].sort(([, a], [, b]) => a.localeCompare(b));
  // A filter from the URL stays visible even when its name has not been loaded.
  if (value && !options.has(value)) sorted.push([value, `Selected ${label.toLowerCase()}`]);
  return (
    <label className="field">
      {label}
      <select
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      >
        <option value="">{any}</option>
        {sorted.map(([id, name]) => (
          <option key={id} value={id}>
            {name}
          </option>
        ))}
      </select>
    </label>
  );
}

/**
 * A date input with its own draft: typing passes through empty and half-typed values, which must
 * not reset the field. A complete date is applied at once; anything else when focus leaves.
 */
function DateField({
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

export function HistoryFilters({
  params,
  filters,
  games,
  roster,
  onChange,
  onClear,
}: {
  params: URLSearchParams;
  /** The values the request uses; a rejected URL value shows as no filter. */
  filters: GameHistoryFilters;
  games: readonly GameHistoryItem[];
  roster: readonly PlaygroupPlayer[];
  onChange: (name: FilterName, value: string) => void;
  onClear: () => void;
}) {
  const { players, decks, commanders } = optionsOf(games, roster);
  const value = (name: FilterName) => filters[name] ?? '';
  const date = (name: 'date_from' | 'date_to', label: string) => (
    <DateField
      label={label}
      value={value(name)}
      onCommit={(next) => {
        onChange(name, next);
      }}
    />
  );
  return (
    <form
      className="history-filters"
      aria-label="Filter games"
      onSubmit={(event) => {
        event.preventDefault();
      }}
    >
      <Picker
        label="Player"
        any="Any player"
        value={value('player_id')}
        options={players}
        onChange={(next) => {
          onChange('player_id', next);
        }}
      />
      <Picker
        label="Deck"
        any="Any deck"
        value={value('deck_id')}
        options={decks}
        onChange={(next) => {
          onChange('deck_id', next);
        }}
      />
      <Picker
        label="Commander"
        any="Any commander"
        value={value('commander')}
        options={commanders}
        onChange={(next) => {
          onChange('commander', next);
        }}
      />
      {date('date_from', 'From')}
      {date('date_to', 'To')}
      {FILTER_NAMES.some((name) => params.has(name)) ? (
        <button type="button" onClick={onClear}>
          Clear filters
        </button>
      ) : null}
    </form>
  );
}
