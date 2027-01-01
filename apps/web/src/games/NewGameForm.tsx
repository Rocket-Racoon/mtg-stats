import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router';
import { ApiError, useCreateGame, type TrustMode } from '@mtg-stats/api-client';
import { errorMessage, errorRequestId } from '../errors/message';
import { fieldErrorsFromDetails } from '../pages/auth/errors';
import { TextField } from '../ui/TextField';

/**
 * The numeric settings, with the app's defaults and the API's bounds. No endpoint returns a
 * playgroup's own defaults yet, so a field the user leaves alone is not sent and the server
 * applies the playgroup's.
 */
const NUMBERS = [
  { name: 'starting_life', label: 'Starting life', initial: '40', max: 999 },
  { name: 'commander_damage_threshold', label: 'Commander damage to lose', initial: '21', max: 99 },
  { name: 'poison_threshold', label: 'Poison counters to lose', initial: '10', max: 99 },
] as const;

type NumberName = (typeof NUMBERS)[number]['name'];

const MODES: readonly { value: TrustMode; label: string; help: string }[] = [
  { value: 'casual', label: 'Casual', help: 'Casual: anyone can edit any seat' },
  {
    value: 'strict',
    label: 'Strict',
    help: 'Strict: players edit their own seat and the damage they deal; the host edits everything',
  },
];

const inputId = (name: NumberName) => `game-${name}`;

/** "New game" on a playgroup's home (S-6.2.1): creates the game and opens its lobby. */
export function NewGameForm({ playgroupId }: { playgroupId: string }) {
  const create = useCreateGame(playgroupId);
  const navigate = useNavigate();
  const [edited, setEdited] = useState<Partial<Record<NumberName, string>>>({});
  const [trustMode, setTrustMode] = useState<TrustMode>('casual');
  const [takeSeat, setTakeSeat] = useState(true);
  const [errors, setErrors] = useState<Partial<Record<NumberName, string>>>({});

  const showErrors = (found: typeof errors) => {
    setErrors(found);
    const first = NUMBERS.find((field) => found[field.name]);
    if (first) document.getElementById(inputId(first.name))?.focus();
  };

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (create.isPending) return;
    const found: typeof errors = {};
    const numbers: Partial<Record<NumberName, number>> = {};
    for (const { name, max } of NUMBERS) {
      const raw = edited[name];
      if (raw === undefined) continue;
      const value = Number(raw);
      if (Number.isInteger(value) && value >= 1 && value <= max) numbers[name] = value;
      else found[name] = `Enter a whole number from 1 to ${String(max)}.`;
    }
    showErrors(found);
    if (Object.keys(found).length > 0) return;
    create.mutate(
      { ...numbers, trust_mode: trustMode, take_seat: takeSeat },
      {
        onSuccess: (game) => {
          void navigate(`/playgroups/${playgroupId}/games/${game.id}`);
        },
        onError: (error) => {
          if (error instanceof ApiError && error.code === 'validation_error') {
            showErrors(fieldErrorsFromDetails(error));
          }
        },
      },
    );
  };

  const requestId = errorRequestId(create.error);

  return (
    <form onSubmit={onSubmit} noValidate aria-label="New game">
      {NUMBERS.map(({ name, label, initial, max }) => (
        <TextField
          key={name}
          id={inputId(name)}
          label={label}
          type="number"
          min={1}
          max={max}
          value={edited[name] ?? initial}
          error={errors[name] ?? null}
          onChange={(event) => {
            const { value } = event.target;
            setEdited((current) => ({ ...current, [name]: value }));
          }}
        />
      ))}
      <fieldset>
        <legend>Trust mode</legend>
        {MODES.map(({ value, label, help }) => (
          <div key={value}>
            <label className="choice">
              <input
                type="radio"
                name="trust_mode"
                value={value}
                checked={trustMode === value}
                aria-describedby={`game-trust-${value}`}
                onChange={() => {
                  setTrustMode(value);
                }}
              />
              {label}
            </label>
            <p id={`game-trust-${value}`}>{help}</p>
          </div>
        ))}
      </fieldset>
      <label className="choice">
        <input
          type="checkbox"
          checked={takeSeat}
          onChange={(event) => {
            setTakeSeat(event.target.checked);
          }}
        />
        Take a seat
      </label>
      {create.isError ? (
        <p role="alert" className="form-error">
          {errorMessage(create.error)}
          {requestId ? ` (request ${requestId})` : ''}
        </p>
      ) : null}
      <button type="submit" aria-disabled={create.isPending}>
        {create.isPending ? 'Creating…' : 'Create game'}
      </button>
    </form>
  );
}
