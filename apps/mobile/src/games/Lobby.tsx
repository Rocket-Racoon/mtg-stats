import type {
  EventPayloads,
  GameSettings,
  LocalEvent,
  PresenceEntry,
  Seat,
  TrustMode,
} from '@mtg-stats/game-core';
import { useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';
import { AppButton } from '../components/AppButton';
import { TextField } from '../components/TextField';

const NUMBERS = [
  { name: 'starting_life', label: 'Starting life', max: 999 },
  { name: 'commander_damage_threshold', label: 'Commander damage to lose', max: 99 },
  { name: 'poison_threshold', label: 'Poison counters to lose', max: 99 },
] as const;

type NumberName = (typeof NUMBERS)[number]['name'];

const MODES: readonly { value: TrustMode; label: string }[] = [
  { value: 'casual', label: 'Casual' },
  { value: 'strict', label: 'Strict' },
];

function deckText(seat: Seat): string {
  const names = seat.commanders.map((commander) => commander.name).filter(Boolean);
  if (names.length > 0) return `Commanders: ${names.join(' + ')}`;
  return seat.deck_version_id ? 'Deck chosen' : 'No deck';
}

/** The host's changes to the settings of a game in the lobby. */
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

  const save = () => {
    const found: typeof errors = {};
    const changed: EventPayloads['settings_changed'] = {};
    for (const { name, max } of NUMBERS) {
      const raw = edited[name];
      if (raw === undefined) continue;
      const value = Number(raw);
      if (!Number.isInteger(value) || value < 1 || value > max) {
        found[name] = `Enter a whole number from 1 to ${max}.`;
      } else if (value !== settings[name]) changed[name] = value;
    }
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    if (trustMode !== null && trustMode !== settings.trust_mode) changed.trust_mode = trustMode;
    setEdited({});
    setTrustMode(null);
    if (Object.keys(changed).length > 0) onChange(changed);
  };

  return (
    <View style={styles.section}>
      {NUMBERS.map(({ name, label }) => (
        <TextField
          key={name}
          label={label}
          keyboardType="number-pad"
          value={edited[name] ?? String(settings[name])}
          error={errors[name]}
          onChangeText={(value) => setEdited((current) => ({ ...current, [name]: value }))}
        />
      ))}
      <View style={styles.row}>
        {MODES.map(({ value, label }) => {
          const selected = (trustMode ?? settings.trust_mode) === value;
          return (
            <AppButton
              key={value}
              label={`${selected ? '● ' : '○ '}${label} mode`}
              onPress={() => setTrustMode(value)}
            />
          );
        })}
      </View>
      <AppButton label="Save settings" onPress={save} />
    </View>
  );
}

/** The seats and settings of a game in the lobby, live for everyone (S-6.2.5). */
export function Lobby({
  seats,
  settings,
  presence,
  isHost,
  isMine,
  isGuestViewer,
  send,
}: {
  seats: readonly Seat[];
  settings: GameSettings;
  presence: readonly PresenceEntry[];
  isHost: boolean;
  isMine: (seat: Seat) => boolean;
  /** This device plays as a guest, so its own seat gets the badge. */
  isGuestViewer: boolean;
  send: (event: LocalEvent) => void;
}) {
  /** The guest's own seat, while "Leave" waits for a confirmation. */
  const [leaving, setLeaving] = useState<number | null>(null);

  const remove = (seat: Seat) => {
    // A guest who leaves can't get their name back, so ask first.
    if (isGuestViewer && isMine(seat)) setLeaving(seat.seat);
    else send({ type: 'seat_left', payload: { seat: seat.seat } });
  };

  return (
    <ScrollView contentContainerStyle={styles.container} keyboardShouldPersistTaps="handled">
      <Text accessibilityRole="header" style={styles.title}>
        Seats
      </Text>
      {seats.length === 0 ? <Text>No one is seated yet.</Text> : null}
      {seats.map((seat) => {
        const connected = presence.some((entry) => entry.player_id === seat.player_id);
        const mine = isMine(seat);
        return (
          <View key={seat.seat} style={styles.seat} testID={`seat-${seat.seat}`}>
            <Text style={styles.name}>
              Seat {seat.seat}: {seat.name}
              {mine ? ' (you)' : ''}
            </Text>
            {isGuestViewer && mine ? <Text>Guest</Text> : null}
            <Text>{deckText(seat)}</Text>
            <Text>{connected ? '● Connected' : '○ Not connected'}</Text>
            {isHost || mine ? (
              <AppButton
                label={mine ? 'Leave' : `Remove ${seat.name}`}
                onPress={() => remove(seat)}
              />
            ) : null}
          </View>
        );
      })}
      {leaving !== null ? (
        <View style={styles.section}>
          <Text accessibilityRole="alert">Leave the game? Your seat is removed for everyone.</Text>
          <AppButton
            label="Leave game"
            onPress={() => {
              setLeaving(null);
              send({ type: 'seat_left', payload: { seat: leaving } });
            }}
          />
          <AppButton label="Cancel" onPress={() => setLeaving(null)} />
        </View>
      ) : null}
      <Text accessibilityRole="header" style={styles.title}>
        Settings
      </Text>
      <Text>Starting life: {settings.starting_life}</Text>
      <Text>Commander damage to lose: {settings.commander_damage_threshold}</Text>
      <Text>Poison counters to lose: {settings.poison_threshold}</Text>
      <Text>Trust mode: {MODES.find((mode) => mode.value === settings.trust_mode)?.label}</Text>
      {isHost ? (
        <SettingsForm
          settings={settings}
          onChange={(payload) => send({ type: 'settings_changed', payload })}
        />
      ) : null}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: { alignItems: 'stretch', gap: 8, padding: 16 },
  section: { alignSelf: 'stretch', gap: 8 },
  row: { flexDirection: 'row', gap: 8 },
  title: { fontSize: 18, fontWeight: '600' },
  seat: { borderWidth: 1, borderColor: '#9ca3af', borderRadius: 8, padding: 8, gap: 4 },
  name: { fontSize: 16, fontWeight: '600' },
});
