import { useJoinGame } from '@mtg-stats/api-client';
import { useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, Text } from 'react-native';
import { AppButton } from '../components/AppButton';
import { goBackOrHome } from '../components/DeepLinkScreen';
import { FormError, TextField, type TextInputInstance } from '../components/TextField';
import { useSession } from '../session/SessionProvider';
import { requireValue, validateDisplayName } from '../session/validation';
import { GameScreen } from './GameScreen';
import { useGuestSeats } from './guestSeats';
import { joinErrors, type JoinErrors } from './joinErrors';

/** Codes are case-insensitive, and people type them with spaces. */
export function normalizeCode(value: string): string {
  return value.replace(/\s+/g, '').toUpperCase();
}

const WEEK_MS = 7 * 24 * 60 * 60 * 1000;

/** The seat this device is playing from. `guestToken` is absent for a signed-in user. */
interface Seated {
  code: string;
  gameId: string;
  guestToken?: string;
}

/**
 * Join a game by its short code (S-6.2.2). A signed-in user takes a seat under their own account;
 * anyone else joins as a guest with a display name.
 */
export function JoinGame({ initialCode = '' }: { initialCode?: string }) {
  const { status } = useSession();
  const join = useJoinGame();
  const seats = useGuestSeats((s) => s.seats);
  const load = useGuestSeats((s) => s.load);
  const save = useGuestSeats((s) => s.save);
  const forget = useGuestSeats((s) => s.forget);
  const [code, setCode] = useState(initialCode);
  const [name, setName] = useState('');
  const [errors, setErrors] = useState<JoinErrors>({});
  const [seated, setSeated] = useState<Seated | null>(null);
  const codeRef = useRef<TextInputInstance>(null);
  const nameRef = useRef<TextInputInstance>(null);

  useEffect(() => {
    void load();
  }, [load]);

  const signedIn = status === 'signed-in';
  const restoring = status === 'restoring';
  const wanted = normalizeCode(code);
  const saved = seats[wanted];
  // A guest who opens their game's link goes straight back to their seat.
  const linked = seats[normalizeCode(initialCode)];
  if (seated === null && status === 'signed-out' && linked) {
    setSeated({
      code: normalizeCode(initialCode),
      gameId: linked.gameId,
      guestToken: linked.token,
    });
  }

  const playSavedSeat = () => {
    if (saved) setSeated({ code: wanted, gameId: saved.gameId, guestToken: saved.token });
  };

  const show = (found: JoinErrors) => {
    setErrors(found);
    if (found.code) codeRef.current?.focus();
    else if (found.name) nameRef.current?.focus();
  };

  const submit = () => {
    // While the session restores, a user would be joined as a guest.
    if (join.isPending || restoring) return;
    // Joining again would need a new name and take a second seat.
    if (!signedIn && saved) return playSavedSeat();
    const found: JoinErrors = {
      code: requireValue('Game code', wanted) ?? undefined,
      name: signedIn ? undefined : (validateDisplayName(name) ?? undefined),
    };
    if (found.code || found.name) return show(found);
    setErrors({});
    join.mutate(signedIn ? { code: wanted } : { code: wanted, display_name: name.trim() }, {
      onSuccess: (joined) => {
        const guestToken = joined.guest_token ?? undefined;
        if (guestToken) {
          save(wanted, {
            gameId: joined.game_id,
            token: guestToken,
            expiresAt:
              joined.guest_token_expires_at ?? new Date(Date.now() + WEEK_MS).toISOString(),
          });
        }
        setSeated({ code: wanted, gameId: joined.game_id, guestToken });
      },
      onError: (error) => show(joinErrors(error)),
    });
  };

  if (seated) {
    const leave = () => {
      if (seated.guestToken) forget(seated.code);
      setCode('');
      setSeated(null);
    };
    return (
      <GameScreen
        key={seated.gameId}
        gameId={seated.gameId}
        guestToken={seated.guestToken}
        onLeave={leave}
      />
    );
  }

  return (
    <ScrollView contentContainerStyle={styles.container} keyboardShouldPersistTaps="handled">
      <Text accessibilityRole="header" style={styles.title}>
        Join game
      </Text>
      {initialCode ? (
        <Text>
          Code: <Text testID="join-screen-value">{initialCode}</Text>
        </Text>
      ) : null}
      {errors.form ? <FormError message={errors.form} testID="join-form-error" /> : null}
      <TextField
        label="Game code"
        testID="join-code"
        inputRef={codeRef}
        value={code}
        onChangeText={setCode}
        error={errors.code}
        autoCapitalize="characters"
        autoCorrect={false}
        onSubmitEditing={submit}
      />
      {status === 'signed-out' ? (
        <TextField
          label="Display name"
          testID="join-name"
          inputRef={nameRef}
          value={name}
          onChangeText={setName}
          error={errors.name}
          onSubmitEditing={submit}
        />
      ) : errors.name ? (
        <FormError message={errors.name} />
      ) : null}
      {signedIn && saved ? (
        <>
          <Text>
            This phone has a guest seat in this game. Joining takes a second seat under your
            account.
          </Text>
          <AppButton label="Continue as guest" onPress={playSavedSeat} />
        </>
      ) : null}
      {restoring ? <Text>Restoring your session…</Text> : null}
      <AppButton
        label={join.isPending ? 'Joining…' : signedIn ? 'Join game' : 'Join as guest'}
        onPress={submit}
        disabled={join.isPending || restoring}
        busy={join.isPending}
        testID="join-submit"
      />
      <AppButton label="Back to app" onPress={goBackOrHome} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 },
  title: { fontSize: 24, fontWeight: '600' },
});
