import { createDeltaBatcher, type DeltaBatcher } from '@mtg-stats/game-core';
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { AppState, StyleSheet, Text, View } from 'react-native';
import {
  GestureDetector,
  useExclusiveGestures,
  useLongPressGesture,
  useTapGesture,
} from 'react-native-gesture-handler';

const HOLD_MS = 500;
const REPEAT_MS = 600;
const HOLD_STEP = 10;

const signed = (delta: number) => (delta > 0 ? `+${delta}` : `−${-delta}`);

/** The pending life change of my seat, from the shared delta batcher (S-6.4.3). */
function useLifeBatch(allowed: boolean, commit: (delta: number) => void) {
  // `commit` is taken once: the control is keyed by seat, and the screen's sender is stable.
  const [batcher] = useState(() =>
    createDeltaBatcher({
      commit,
      setTimer: (callback, ms) => {
        const id = setTimeout(callback, ms);
        return () => clearTimeout(id);
      },
    }),
  );
  const delta = useSyncExternalStore(batcher.subscribe, batcher.getDelta);

  useEffect(() => {
    if (!allowed) batcher.cancel();
  }, [allowed, batcher]);
  // Timers stop in the background, so what is pending is sent on the way out.
  useEffect(() => {
    const subscription = AppState.addEventListener('change', (next) => {
      if (next !== 'active') batcher.flush();
    });
    return () => subscription.remove();
  }, [batcher]);
  // Leaving the table sends what is pending. A layout cleanup runs before the passive one that
  // stops the sync engine.
  useLayoutEffect(() => () => batcher.flush(), [batcher]);

  return { delta, batcher };
}

/** One half of the life area: a tap is ±1, holding is ±10 and again every 600 ms. */
function Half({
  direction,
  allowed,
  batcher,
}: {
  direction: 1 | -1;
  allowed: boolean;
  batcher: DeltaBatcher;
}) {
  const name = direction > 0 ? 'up' : 'down';
  const repeat = useRef<ReturnType<typeof setInterval>>(undefined);
  const stop = () => clearInterval(repeat.current);
  useEffect(() => () => clearInterval(repeat.current), []);

  const hold = useLongPressGesture({
    testID: `life-hold-${name}`,
    runOnJS: true,
    enabled: allowed,
    minDuration: HOLD_MS,
    onActivate: () => {
      stop();
      batcher.hold();
      batcher.add(direction * HOLD_STEP);
      repeat.current = setInterval(() => batcher.add(direction * HOLD_STEP), REPEAT_MS);
    },
    onFinalize: () => {
      stop();
      batcher.release();
    },
  });
  const tap = useTapGesture({
    testID: `life-tap-${name}`,
    runOnJS: true,
    enabled: allowed,
    maxDuration: HOLD_MS - 1,
    onActivate: () => batcher.add(direction),
  });
  const gesture = useExclusiveGestures(hold, tap);

  return (
    <GestureDetector gesture={gesture}>
      <View style={[styles.half, direction > 0 ? styles.top : styles.bottom]}>
        {allowed ? <Text style={styles.sign}>{direction > 0 ? '+' : '−'}</Text> : null}
      </View>
    </GestureDetector>
  );
}

/** My life total as a touch area (S-6.5.2), with increment and decrement for screen readers. */
export function LifeControl({
  label,
  life,
  allowed,
  onChange,
}: {
  label: string;
  life: number;
  allowed: boolean;
  /** One batch of changes, as a single `life_changed`. */
  onChange: (delta: number) => void;
}) {
  const { delta, batcher } = useLifeBatch(allowed, onChange);
  return (
    <View
      accessible
      accessibilityRole="adjustable"
      accessibilityLabel={delta === 0 ? label : `${label}, pending ${signed(delta)}`}
      accessibilityState={{ disabled: !allowed }}
      accessibilityActions={allowed ? [{ name: 'increment' }, { name: 'decrement' }] : []}
      onAccessibilityAction={({ nativeEvent }) => {
        if (!allowed) return;
        if (nativeEvent.actionName === 'increment') batcher.add(1);
        if (nativeEvent.actionName === 'decrement') batcher.add(-1);
      }}
      style={styles.area}
      testID="life-control"
    >
      <Half direction={1} allowed={allowed} batcher={batcher} />
      <Half direction={-1} allowed={allowed} batcher={batcher} />
      <View style={styles.overlay} pointerEvents="none">
        <Text style={styles.life} adjustsFontSizeToFit numberOfLines={1}>
          {life}
        </Text>
        {delta !== 0 ? <Text style={styles.badge}>{signed(delta)}</Text> : null}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  area: { flex: 1, alignSelf: 'stretch', minHeight: 120 },
  half: { flex: 1, alignItems: 'center', backgroundColor: '#f3f4f6' },
  top: { justifyContent: 'flex-start', borderTopLeftRadius: 8, borderTopRightRadius: 8 },
  bottom: { justifyContent: 'flex-end', borderBottomLeftRadius: 8, borderBottomRightRadius: 8 },
  sign: { fontSize: 24, color: '#6b7280' },
  overlay: {
    position: 'absolute',
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
    alignItems: 'center',
    justifyContent: 'center',
  },
  life: { fontSize: 96, fontWeight: '700' },
  badge: { fontSize: 24, fontWeight: '700' },
});
