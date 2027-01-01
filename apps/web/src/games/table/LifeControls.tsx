import { createDeltaBatcher } from '@mtg-stats/game-core';
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { trackPending } from './pending-batches';

const HOLD_MS = 500;
const REPEAT_MS = 600;
const HOLD_STEP = 10;

const signed = (delta: number) => (delta > 0 ? `+${delta}` : `−${-delta}`);

/**
 * One pending change, from its buttons and keys (S-6.4.3): a seat's life, or a counter (S-6.4.5),
 * which gives its `value` so that a batch never takes it below 0.
 */
export function useLifeBatch(
  allowed: boolean,
  commit: (delta: number) => void,
  value = Number.POSITIVE_INFINITY,
) {
  // The latest value, for the callbacks that are created once.
  const [latest] = useState(() => {
    let current = value;
    return {
      get: () => current,
      set: (next: number) => {
        current = next;
      },
    };
  });
  useLayoutEffect(() => latest.set(value), [latest, value]);
  const [batcher] = useState(() =>
    createDeltaBatcher({
      // The value may have dropped since the taps, through another device.
      commit: (delta) => {
        const kept = Math.max(delta, -latest.get());
        if (kept !== 0) commit(kept);
      },
      setTimer: (callback, ms) => {
        const id = window.setTimeout(callback, ms);
        return () => window.clearTimeout(id);
      },
    }),
  );
  const delta = useSyncExternalStore(batcher.subscribe, batcher.getDelta);
  const holdTimer = useRef<number>(undefined);
  const repeatTimer = useRef<number>(undefined);
  /** True once a press became a hold, so the click that ends it adds nothing. */
  const held = useRef(false);

  const [actions] = useState(() => {
    const add = (amount: number) =>
      batcher.add(Math.max(amount, -latest.get() - batcher.getDelta()));
    const stopTimers = () => {
      window.clearTimeout(holdTimer.current);
      window.clearInterval(repeatTimer.current);
    };
    const release = () => {
      stopTimers();
      batcher.release();
    };
    const cancel = () => {
      stopTimers();
      batcher.cancel();
    };
    return {
      add,
      flush: () => batcher.flush(),
      leave() {
        stopTimers();
        batcher.flush();
      },
      cancel,
      release,
      press(direction: 1 | -1) {
        stopTimers();
        held.current = false;
        batcher.hold();
        holdTimer.current = window.setTimeout(() => {
          held.current = true;
          add(direction * HOLD_STEP);
          repeatTimer.current = window.setInterval(() => add(direction * HOLD_STEP), REPEAT_MS);
        }, HOLD_MS);
      },
      /** A click from a pointer (`detail` > 0) or from Enter or Space on the button. */
      click(direction: 1 | -1, detail: number) {
        if (detail === 0 || !held.current) add(direction);
        held.current = false;
      },
    };
  });

  useEffect(() => {
    if (!allowed) actions.cancel();
  }, [allowed, actions]);
  // Leaving the table sends what is pending. A layout cleanup runs before the passive one in
  // `useLiveGame` that stops the sync engine.
  useLayoutEffect(() => actions.leave, [actions]);

  // So that "Undo" can discard it (S-6.6.3).
  useLayoutEffect(
    () => (delta === 0 ? undefined : trackPending(actions.cancel)),
    [delta === 0, actions], // eslint-disable-line react-hooks/exhaustive-deps
  );

  useEffect(() => {
    if (delta === 0) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') actions.cancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [delta, actions]);

  return { delta, ...actions };
}

export type LifeBatch = ReturnType<typeof useLifeBatch>;

/** A life total or counter between its "−" and "+" buttons, with the pending change above. */
export function LifeControls({
  name,
  noun = 'life',
  allowed,
  batch,
  children,
}: {
  name: string;
  noun?: string;
  allowed: boolean;
  batch: LifeBatch;
  children: ReactNode;
}) {
  const button = (direction: 1 | -1) => (
    <button
      type="button"
      className="life-button"
      aria-label={direction > 0 ? `Add 1 ${noun} to ${name}` : `Remove 1 ${noun} from ${name}`}
      disabled={!allowed}
      onPointerDown={(e) => {
        if (e.button <= 0) batch.press(direction);
      }}
      onPointerUp={batch.release}
      onPointerLeave={batch.release}
      onPointerCancel={batch.release}
      onBlur={batch.release}
      onContextMenu={(e) => e.preventDefault()}
      onClick={(e) => batch.click(direction, e.detail)}
    >
      {direction > 0 ? '+' : '−'}
    </button>
  );
  return (
    <div className="life-row">
      {button(-1)}
      {children}
      {button(1)}
      <output className="life-pending">
        {batch.delta !== 0 && (
          <span className="life-badge">
            {signed(batch.delta)}
            <button
              type="button"
              aria-label={`Discard ${signed(batch.delta)} ${noun} for ${name}`}
              onClick={batch.cancel}
            >
              ×
            </button>
          </span>
        )}
      </output>
    </div>
  );
}
