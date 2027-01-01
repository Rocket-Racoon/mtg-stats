import type { GameState } from '@mtg-stats/game-core';
import { useEffect, useRef, useState } from 'react';
import { seatName } from './seat-info';

/** `m:ss`, or `h:mm:ss` from one hour. */
function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const seconds = String(total % 60).padStart(2, '0');
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}`
    : `${minutes}:${seconds}`;
}

/** Time since `game_started`, by this device's clock against the server's `started_at`. */
function Elapsed({ startedAt }: { startedAt: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  const started = Date.parse(startedAt ?? '');
  return <>{Number.isNaN(started) ? '—' : formatElapsed(now - started)}</>;
}

/** Whose turn it is, the counters, the game clock and "Pass turn" (S-6.4.6). */
export function TurnBar({
  state,
  canPass,
  passing,
  onPassTurn,
}: {
  state: GameState;
  canPass: boolean;
  /** A pass is on its way to the server. */
  passing: boolean;
  onPassTurn: () => void;
}) {
  const barRef = useRef<HTMLElement>(null);
  const passedRef = useRef(false);
  const active = state.seats.find((s) => s.seat === state.active_seat);

  // The button goes away when the turn leaves a player who is not the host: keep the focus here.
  useEffect(() => {
    if (passedRef.current && !canPass) barRef.current?.focus();
    passedRef.current = false;
  }, [canPass, state.turn]);

  return (
    <section ref={barRef} className="turn-bar" aria-label="Turn" tabIndex={-1}>
      <dl>
        <div>
          <dt>Active player</dt>
          <dd>{active ? seatName(active) : '—'}</dd>
        </div>
        {/* D4: the game's "turn count" is the round. */}
        <div>
          <dt>Turn count (rounds)</dt>
          <dd>{state.round}</dd>
        </div>
        <div>
          <dt>Individual turn</dt>
          <dd>{state.turn}</dd>
        </div>
        <div>
          <dt>Elapsed</dt>
          <dd>
            <Elapsed startedAt={state.started_at} />
          </dd>
        </div>
      </dl>
      {canPass && (
        <button
          type="button"
          aria-disabled={passing}
          onClick={() => {
            if (passing) return;
            passedRef.current = true;
            onPassTurn();
          }}
        >
          Pass turn
        </button>
      )}
    </section>
  );
}
