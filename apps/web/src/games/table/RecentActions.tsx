import {
  canRevert,
  describeEvent,
  revertOf,
  type EventEnvelope,
  type GameState,
  type UndoActor,
} from '@mtg-stats/game-core';
import { useEffect, useRef, useState } from 'react';
import type { LiveGame } from '../useLiveGame';
import { seatName } from './seat-info';

export const RECENT_ACTIONS = 20;

function actorName(state: GameState, actor: EventEnvelope['actor']): string {
  if (actor.kind === 'system') return 'the app';
  const seat = state.seats.find((s) => s.player_id === actor.player_id);
  // Only the host acts without a seat.
  return seat ? seatName(seat) : 'the host';
}

/**
 * The last 20 events, newest first, with "Revert" where allowed (S-6.6.3). Which events are listed
 * is fixed until "Show new actions" is pressed, so that no button moves under a finger; what has
 * been reverted is always current.
 */
export function RecentActions({
  live,
  who,
  busy,
  onRevert,
  onClose,
}: {
  live: LiveGame;
  who: UndoActor;
  /** An action is on its way to the server. */
  busy: boolean;
  onRevert: (seq: number) => void;
  onClose: () => void;
}) {
  const { confirmed, history } = live;
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [until, setUntil] = useState(confirmed?.last_seq ?? null);
  if (until === null && confirmed) setUntil(confirmed.last_seq);
  useEffect(() => headingRef.current?.focus(), []);

  const listed = history.filter((e) => e.seq! <= (until ?? 0)).slice(-RECENT_ACTIONS);
  const newer = history.filter((e) => e.seq! > (until ?? Infinity)).length;

  return (
    <section
      className="recent-actions"
      aria-labelledby="recent-title"
      onKeyDown={(event) => {
        if (event.key === 'Escape') onClose();
      }}
    >
      <div className="recent-head">
        <h3 id="recent-title" ref={headingRef} tabIndex={-1}>
          Recent actions
        </h3>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
      <button
        type="button"
        aria-disabled={newer === 0}
        onClick={() => {
          if (newer > 0) setUntil(confirmed!.last_seq);
        }}
      >
        Show new actions ({newer})
      </button>
      {who.role === 'host' && (
        <p>Older actions cannot be undone. Fix those values with a host correction.</p>
      )}
      {listed.length === 0 && <p>No actions to show yet.</p>}
      {confirmed && (
        <ol aria-label="Actions, newest first">
          {[...listed].reverse().map((event) => {
            const seq = event.seq!;
            const words = describeEvent(event, confirmed, history);
            const revert = revertOf(confirmed, history, seq);
            const reverted = confirmed.reverted.includes(seq);
            return (
              <li key={seq} tabIndex={-1}>
                <div>
                  {reverted ? <del>{words}</del> : <span>{words}</span>}
                  <span className="recent-note">
                    {reverted
                      ? `reverted by ${revert ? actorName(confirmed, revert.actor) : 'someone'}`
                      : confirmed.voided.includes(seq)
                        ? 'skipped: no longer possible'
                        : `by ${actorName(confirmed, event.actor)}`}
                  </span>
                </div>
                {canRevert(confirmed, history, who, seq) && (
                  <button
                    type="button"
                    aria-label={`Revert ${words}`}
                    aria-disabled={busy}
                    onClick={(click) => {
                      if (busy) return;
                      // The button goes away once reverted: keep the focus on its row.
                      click.currentTarget.closest('li')?.focus();
                      onRevert(seq);
                    }}
                  >
                    Revert
                  </button>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
