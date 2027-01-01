import { SOCKET_CLOSE_CODES, type LocalEvent, type Seat } from '@mtg-stats/game-core';
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { useToastStore } from '../ui/toasts';
import { LobbyRoster, PlaygroupGuestIds } from './LobbyRoster';
import { LobbySettings } from './LobbySettings';
import { StartGame, type FirstPlayer } from './StartGame';
import { useConnectionNotice } from './useConnectionNotice';
import { useLiveGame, type LiveGame } from './useLiveGame';

const PHASE_TEXT = {
  lobby: 'Waiting for the host to start the game.',
  active: 'The game has started.',
  ending: 'The game is ending.',
  finished: 'This game is over.',
  abandoned: 'This game was abandoned.',
} as const;

const showRefused = () => useToastStore.getState().push('error', 'A change was not accepted.');

function statusText(live: LiveGame, notice: string): string | null {
  // Nothing on screen yet: say that it is coming.
  if (!live.state && live.status !== 'closed' && live.status !== 'online') return 'Connecting…';
  if (live.status !== 'closed') return notice || null;
  if (live.closeCode === SOCKET_CLOSE_CODES.unauthenticated) {
    return 'Your access to this game has expired.';
  }
  if (live.closeCode === SOCKET_CLOSE_CODES.forbidden) return "You don't have a seat in this game.";
  return "This game can't be opened.";
}

/** The lobby of one game, live over its socket (S-6.2.2, S-6.2.5, S-6.2.6). */
export function LiveLobby({
  gameId,
  playgroupId,
  guestToken,
  code,
  showHeading = true,
  onLeave,
  onRemoveSeat,
}: {
  gameId: string;
  /** Given on the playgroup's own lobby route, whose viewer can read its roster. */
  playgroupId?: string | undefined;
  guestToken?: string | undefined;
  /** The short code, so the table can lead back here. */
  code?: string | undefined;
  showHeading?: boolean;
  /** Offered once this game can no longer be played, or the viewer's seat is gone. */
  onLeave?: (() => void) | undefined;
  /** Given for a guest seat: forgets it on this device. */
  onRemoveSeat?: (() => void) | undefined;
}) {
  const [confirming, setConfirming] = useState(false);
  /** The guest's own seat, while "Leave" waits for a confirmation. */
  const [leaving, setLeaving] = useState<number | null>(null);
  const live = useLiveGame(gameId, guestToken);
  const { submit, rejection, dismissRejection } = live;
  const notice = useConnectionNotice(live);
  const navigate = useNavigate();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);

  // The phase the server stored: a start still on its way must not look like one.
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
  const inLobby = !closed && !removed && phase === 'lobby';
  const isHost = live.role === 'host';

  const tablePath = playgroupId
    ? `/playgroups/${playgroupId}/games/${gameId}/table`
    : `/games/${gameId}/table${guestToken ? '?as=guest' : ''}`;

  // Everyone who was waiting moves to the table when the game starts. Someone who opens the lobby
  // of a running game (coming back from the table) stays.
  const waited = useRef(false);
  useEffect(() => {
    // Someone removed while waiting has no seat at the table.
    if (removed) waited.current = false;
    else if (phase === 'lobby') waited.current = true;
    else if (phase === 'active' && waited.current) {
      waited.current = false;
      void navigate(tablePath, { state: { code } });
    }
  }, [phase, removed, navigate, tablePath, code]);

  useEffect(() => {
    if (!rejection) return;
    showRefused();
    dismissRejection();
  }, [rejection, dismissRejection]);

  const send = (event: LocalEvent) => {
    if (!submit(event).ok) showRefused();
  };

  const start = (first: FirstPlayer) => {
    const random = first === 'random';
    send({
      type: 'game_started',
      payload: {
        // With `random_first_seat` this seat is a placeholder: the server draws the real one.
        first_seat: random ? seats[0]!.seat : first,
        started_at: new Date().toISOString(), // the server overwrites it
        ...(random ? { random_first_seat: true } : {}),
      },
    });
  };

  const roster = (guestIds: ReadonlySet<string>) => (
    <LobbyRoster
      seats={seats}
      presence={live.presence}
      isMine={isMine}
      isGuest={(seat) =>
        (guestToken !== undefined && isMine(seat)) ||
        (seat.player_id !== null && guestIds.has(seat.player_id))
      }
      canRemove={(seat) => inLobby && (isHost || isMine(seat))}
      onRemove={(seat) => {
        // A guest who leaves can't get their name back, so ask first.
        if (guestToken && seats.some((s) => s.seat === seat && isMine(s))) setLeaving(seat);
        else send({ type: 'seat_left', payload: { seat } });
      }}
    />
  );

  return (
    <>
      {showHeading ? (
        <h3 ref={heading} tabIndex={-1}>
          Game lobby
        </h3>
      ) : null}
      <p role="status">
        {removed
          ? "You're no longer at this table."
          : (statusText(live, notice) ?? (phase ? PHASE_TEXT[phase] : null))}
      </p>
      {live.state ? (
        <>
          <h4>Seats</h4>
          {playgroupId ? (
            <PlaygroupGuestIds
              playgroupId={playgroupId}
              playerIds={seats.flatMap((seat) => seat.player_id ?? [])}
            >
              {roster}
            </PlaygroupGuestIds>
          ) : (
            roster(new Set())
          )}
          <LobbySettings
            settings={live.state.settings}
            onChange={
              inLobby && isHost
                ? (payload) => {
                    send({ type: 'settings_changed', payload });
                  }
                : undefined
            }
          />
          {inLobby && isHost ? (
            <StartGame seats={seats} starting={live.state.phase !== 'lobby'} onStart={start} />
          ) : null}
        </>
      ) : null}
      {!over && (phase === 'active' || phase === 'ending') ? (
        <p>
          <Link to={tablePath} state={{ code }}>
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
      {leaving !== null && inLobby ? (
        <ConfirmDialog
          title="Leave the game?"
          confirmLabel="Leave game"
          onConfirm={() => {
            setLeaving(null);
            send({ type: 'seat_left', payload: { seat: leaving } });
          }}
          onCancel={() => {
            setLeaving(null);
          }}
        >
          <p>Your seat is removed for everyone.</p>
        </ConfirmDialog>
      ) : null}
      {over && onLeave ? (
        <button type="button" onClick={onLeave}>
          Join another game
        </button>
      ) : null}
    </>
  );
}
