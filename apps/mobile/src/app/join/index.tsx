import { Stack, useLocalSearchParams } from 'expo-router';
import { useColdStartBack } from '../../components/DeepLinkScreen';
import { JoinGame } from '../../games/JoinGame';

// Type a code by hand (S-6.2.2). Public, so someone without an account can join as a guest.
export default function JoinByCode() {
  const { code } = useLocalSearchParams<{ code?: string }>();
  useColdStartBack();
  return (
    <>
      <Stack.Screen options={{ title: 'Join' }} />
      <JoinGame initialCode={code} />
    </>
  );
}
