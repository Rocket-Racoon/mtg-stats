import { Redirect, Stack, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { View } from 'react-native';
import { useColdStartBack } from '../../components/DeepLinkScreen';
import { useGuestSeats } from '../../games/guestSeats';
import { JoinGame, normalizeCode } from '../../games/JoinGame';
import { useSession } from '../../session/SessionProvider';
import { useSessionStore } from '../../session/store';

// Target of mtgstats://join/<code>. A signed-out visitor without a guest seat for the code is sent
// to sign-in and the link is remembered (pendingHref), so signing in returns here (S-2.1.7). From
// sign-in they can also join as a guest.
export default function JoinByLink() {
  const { code } = useLocalSearchParams<{ code: string }>();
  const { status } = useSession();
  const loaded = useGuestSeats((s) => s.loaded);
  const load = useGuestSeats((s) => s.load);
  const hasSeat = useGuestSeats((s) => s.seats[normalizeCode(code)] !== undefined);
  // A guest who was let in stays when their seat is forgotten ("Join another game").
  const [admitted, setAdmitted] = useState(false);
  if (!admitted && status === 'signed-out' && hasSeat) setAdmitted(true);
  const turnedAway = status === 'signed-out' && loaded && !hasSeat && !admitted;
  useColdStartBack();

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    if (turnedAway) useSessionStore.getState().setPendingHref(`/join/${encodeURIComponent(code)}`);
  }, [turnedAway, code]);

  if (turnedAway) return <Redirect href="/sign-in" />;
  if (status === 'restoring' || (status === 'signed-out' && !loaded)) return null;
  return (
    <View style={{ flex: 1 }} testID="join-screen">
      <Stack.Screen options={{ title: 'Join' }} />
      <JoinGame key={code} initialCode={code} />
    </View>
  );
}
