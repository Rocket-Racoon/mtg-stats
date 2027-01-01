import { SOCKET_CLOSE_CODES } from '@mtg-stats/game-core';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { useLiveGame, type LiveGame } from './useLiveGame';

const PHASE_TEXT = {
  lobby: 'Waiting for the host to start the game.',
  active: 'The game has started.',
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
  code,
  onLeave,
  onRemoveSeat,
}: {
  gameId: string;
  guestToken?: string | undefined;
  /** The short code, so the table can lead back here. */
  code: string;
  /** Offered once this game can no longer be played. */
  onLeave: () => void;
  /** Given for a guest seat: forgets it on this device. */
  onRemoveSeat?: (() => void) | undefined;
}) {
  const [confirming, setConfirming] = useState(false);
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
      {!over && (phase === 'active' || phase === 'ending') ? (
        <p>
          <Link to={`/games/${gameId}/table${guestToken ? '?as=guest' : ''}`} state={{ code }}>
            Open the table
          </Link>
        </p>
      ) : null}
      {onRemoveSeat ? (
        <p>
          <button
            type="button"
            onClick={() => {
              setConfirming(true);
            }}
          >
            Not you? Remove this seat from this device
          </button>
        </p>
      ) : null}
      {confirming && onRemoveSeat ? (
        <ConfirmDialog
          title="Remove this seat?"
          confirmLabel="Remove seat"
          onConfirm={onRemoveSeat}
          onCancel={() => {
            setConfirming(false);
          }}
        >
          <p>This device can&apos;t get back to the seat afterwards. The seat stays in the game.</p>
        </ConfirmDialog>
      ) : null}
      {over ? (
        <button type="button" onClick={onLeave}>
          Join another game
        </button>
      ) : null}
    </>
  );
}
