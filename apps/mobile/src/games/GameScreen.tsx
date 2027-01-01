import {
  SOCKET_CLOSE_CODES,
  canChangeLife,
  type LocalEvent,
  type Seat,
} from '@mtg-stats/game-core';
import { Stack } from 'expo-router';
import { useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { AppButton } from '../components/AppButton';
import { goBackOrHome } from '../components/DeepLinkScreen';
import { Lobby } from './Lobby';
import { PersonalTable } from './PersonalTable';
import { useLiveGame, type LiveGame } from './useLiveGame';

const PHASE_TEXT = {
  lobby: 'Waiting for the host to start the game.',
  active: null,
  ending: 'The game is ending.',
  finished: 'This game is over.',
  abandoned: 'This game was abandoned.',
} as const;

function statusText(live: LiveGame): string | null {
  if (live.status === 'closed') {
    if (live.closeCode === SOCKET_CLOSE_CODES.unauthenticated) {
      return 'Your access to this game has expired.';
    }
    if (live.closeCode === SOCKET_CLOSE_CODES.forbidden) {
      return "You don't have a seat in this game.";
    }
    return "This game can't be opened.";
  }
  if (live.status === 'online') return null;
  if (!live.state) return 'Connecting…';
  return live.pendingCount > 0 ? 'Offline — changes will sync' : 'Reconnecting…';
}

/** One game on this device, live over its socket: the lobby, then the game (S-6.2.5). */
export function GameScreen({
  gameId,
  guestToken,
  onLeave,
}: {
  gameId: string;
  guestToken?: string | undefined;
  /** Offered once this game can no longer be played, or the viewer's seat is gone. */
  onLeave: () => void;
}) {
  const live = useLiveGame(gameId, guestToken);
  const [refused, setRefused] = useState(false);

  // The phase the server stored: a change still on its way must not look like one.
  const phase = live.confirmed?.phase;
  const seats = [...(live.state?.seats ?? [])].sort((a, b) => a.seat - b.seat);

  // Seat numbers are reused, so the viewer is recognised by player once the seat is known.
  const [myPlayerId, setMyPlayerId] = useState<string | null>(null);
  const welcomedAs = live.confirmed?.seats.find((s) => s.seat === live.seat)?.player_id;
  if (myPlayerId === null && welcomedAs) setMyPlayerId(welcomedAs);
  const isMine = (seat: Seat) =>
    myPlayerId === null ? seat.seat === live.seat : seat.player_id === myPlayerId;
  const removed =
    live.role === 'player' &&
    myPlayerId !== null &&
    !live.confirmed?.seats.some((s) => s.player_id === myPlayerId);

  const closed = live.status === 'closed';
  const over = closed || removed || phase === 'finished' || phase === 'abandoned';

  const send = (event: LocalEvent) => {
    setRefused(!live.submit(event).ok);
  };

  const playing = !over && (phase === 'active' || phase === 'ending') && live.state !== null;
  const mySeat = seats.find(isMine)?.seat ?? null;

  const status = removed
    ? "You're no longer at this table."
    : (statusText(live) ?? (phase ? PHASE_TEXT[phase] : null));

  return (
    <SafeAreaView style={styles.container} edges={playing ? undefined : []} testID="game-screen">
      {/* The table takes the whole screen. */}
      <Stack.Screen options={{ headerShown: !playing }} />
      <Text
        accessibilityLiveRegion="polite"
        style={status ? styles.status : null}
        testID="game-status"
      >
        {status}
      </Text>
      {refused || live.rejection ? (
        <Text accessibilityRole="alert" style={styles.status}>
          A change was not accepted.
        </Text>
      ) : null}
      {!over && phase === 'lobby' && live.state ? (
        <Lobby
          seats={seats}
          settings={live.state.settings}
          presence={live.presence}
          isHost={live.role === 'host'}
          isMine={isMine}
          isGuestViewer={guestToken !== undefined}
          send={send}
        />
      ) : null}
      {playing && live.state ? (
        <PersonalTable
          state={live.state}
          mySeat={mySeat}
          canChange={mySeat !== null && canChangeLife(live.state, live.role, mySeat, mySeat)}
          onLifeChange={(seat, delta) => send({ type: 'life_changed', payload: { seat, delta } })}
        />
      ) : null}
      <View style={styles.actions}>
        {over ? <AppButton label="Join another game" onPress={onLeave} /> : null}
        {over || phase === 'lobby' || !phase ? (
          <AppButton label="Back to app" onPress={goBackOrHome} />
        ) : null}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignSelf: 'stretch' },
  status: { textAlign: 'center', padding: 4 },
  actions: { flexDirection: 'row', justifyContent: 'center', gap: 8 },
});
