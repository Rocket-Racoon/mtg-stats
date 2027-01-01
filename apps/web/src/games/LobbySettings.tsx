import type { EventPayloads, GameSettings, TrustMode } from '@mtg-stats/game-core';
import { useState, type FormEvent } from 'react';
import { TextField } from '../ui/TextField';
import { MODES, NUMBERS, type NumberName } from './settings-fields';

const inputId = (name: NumberName) => `lobby-${name}`;

/** The host's changes to the settings of a game in the lobby (S-6.2.5). */
function SettingsForm({
  settings,
  onChange,
}: {
  settings: GameSettings;
  onChange: (changed: EventPayloads['settings_changed']) => void;
}) {
  const [edited, setEdited] = useState<Partial<Record<NumberName, string>>>({});
  const [trustMode, setTrustMode] = useState<TrustMode | null>(null);
  const [errors, setErrors] = useState<Partial<Record<NumberName, string>>>({});

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const found: typeof errors = {};
    const changed: EventPayloads['settings_changed'] = {};
    for (const { name, max } of NUMBERS) {
      const raw = edited[name];
      if (raw === undefined) continue;
      const value = Number(raw);
      if (!Number.isInteger(value) || value < 1 || value > max) {
        found[name] = `Enter a whole number from 1 to ${String(max)}.`;
      } else if (value !== settings[name]) changed[name] = value;
    }
    setErrors(found);
    const first = NUMBERS.find((field) => found[field.name]);
    if (first) {
      document.getElementById(inputId(first.name))?.focus();
      return;
    }
    if (trustMode !== null && trustMode !== settings.trust_mode) changed.trust_mode = trustMode;
    setEdited({});
    setTrustMode(null);
    if (Object.keys(changed).length > 0) onChange(changed);
  };

  return (
    <form onSubmit={onSubmit} noValidate aria-label="Change settings">
      {NUMBERS.map(({ name, label, max }) => (
        <TextField
          key={name}
          id={inputId(name)}
          label={label}
          type="number"
          min={1}
          max={max}
          value={edited[name] ?? String(settings[name])}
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
                name="lobby_trust_mode"
                value={value}
                checked={(trustMode ?? settings.trust_mode) === value}
                aria-describedby={`lobby-trust-${value}`}
                onChange={() => {
                  setTrustMode(value);
                }}
              />
              {label}
            </label>
            <p id={`lobby-trust-${value}`}>{help}</p>
          </div>
        ))}
      </fieldset>
      <button type="submit">Save settings</button>
    </form>
  );
}

/** The game's settings: read-only for everyone, editable by the host. */
export function LobbySettings({
  settings,
  onChange,
}: {
  settings: GameSettings;
  /** Given to the host while the game is in the lobby. */
  onChange?: ((changed: EventPayloads['settings_changed']) => void) | undefined;
}) {
  return (
    <section aria-labelledby="lobby-settings-title">
      <h4 id="lobby-settings-title">Settings</h4>
      <ul>
        <li>Starting life: {settings.starting_life}</li>
        <li>Commander damage to lose: {settings.commander_damage_threshold}</li>
        <li>Poison counters to lose: {settings.poison_threshold}</li>
        <li>Trust mode: {MODES.find((mode) => mode.value === settings.trust_mode)?.label}</li>
      </ul>
      {onChange ? <SettingsForm settings={settings} onChange={onChange} /> : null}
    </section>
  );
}
