import { SOCKET_CLOSE_CODES } from '@mtg-stats/game-core';
import { useEffect, useRef } from 'react';
import { useLiveGame, type LiveGame } from './useLiveGame';

const PHASE_TEXT = {
  lobby: 'Waiting for the host to start the game.',
  active: "The game has started. The game table isn't available on the web yet.",
  ending: 'The game is ending.',
  finished: 'This game is over.',
  abandoned: 'This game was abandoned.',
} as const;

function statusText(live: LiveGame): string | null {
  if (live.status === 'connecting') return 'Connecting…';
  if (live.status === 'offline') return 'Connection lost. Reconnecting…';
  if (live.status !== 'closed') return null;
  if (live.closeCode === SOCKET_CLOSE_CODES.unauthenticated) {
    return 'Your access to this game has expired.';
  }
  if (live.closeCode === SOCKET_CLOSE_CODES.forbidden) return "You don't have a seat in this game.";
  return "This game can't be opened.";
}

/** The seats of one game, live over its socket (S-6.2.2). */
export function LiveLobby({
  gameId,
  guestToken,
  onLeave,
}: {
  gameId: string;
  guestToken?: string | undefined;
  /** Offered once this game can no longer be played. */
  onLeave: () => void;
}) {
  const live = useLiveGame(gameId, guestToken);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);

  const phase = live.state?.phase;
  const seats = [...(live.state?.seats ?? [])].sort((a, b) => a.seat - b.seat);
  const over = live.status === 'closed' || phase === 'finished' || phase === 'abandoned';

  return (
    <>
      <h3 ref={heading} tabIndex={-1}>
        Game lobby
      </h3>
      <p role="status">{statusText(live) ?? (phase ? PHASE_TEXT[phase] : null)}</p>
      {live.state ? (
        <ul aria-label="Seats">
          {seats.map((seat) => (
            <li key={seat.seat}>
              Seat {seat.seat}: {seat.name}
              {seat.seat === live.seat ? ' (you)' : ''}
            </li>
          ))}
        </ul>
      ) : null}
      {over ? (
        <button type="button" onClick={onLeave}>
          Join another game
        </button>
      ) : null}
    </>
  );
}
