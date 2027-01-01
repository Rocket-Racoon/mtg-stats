import type { GameState } from '@mtg-stats/game-core';
import { useCallback, useEffect } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router';
import { TableAnnouncer, TableView } from '../games/table/TableView';
import { seatName } from '../games/table/seat-info';
import { findGuestSeat, useGuestSeats } from '../games/guest-seats';
import { useLiveGame, type LiveGame } from '../games/useLiveGame';
import { useSession } from '../session/session';
import { useToastStore } from '../ui/toasts';

const showRefused = () => useToastStore.getState().push('error', 'A change was not accepted.');

function phaseText(state: GameState): string {
  if (state.phase === 'lobby') return 'In the lobby. The game has not started.';
  if (state.phase === 'active') return `Turn ${state.turn}, round ${state.round}`;
  if (state.phase === 'ending') return 'The game is ending.';
  if (state.phase === 'abandoned') return 'The game was abandoned.';
  const winner = state.seats.find((s) => s.seat === state.winner_seat);
  return winner ? `Game finished. Winner: ${seatName(winner)}` : 'Game finished.';
}

/** What to say about the connection; empty while it is fine. */
function connectionText({ status, closeCode, state }: LiveGame): string {
  if (status === 'online') return '';
  if (status === 'closed') {
    if (closeCode === 4403) return "You can't watch this game.";
    if (closeCode === 4404) return 'This game does not exist.';
    return 'Disconnected from the game.';
  }
  return state ? 'Connection lost. Reconnecting…' : 'Connecting to the game…';
}

function Table({
  gameId,
  guestToken,
  back,
}: {
  gameId: string;
  guestToken: string | undefined;
  back: { to: string; label: string };
}) {
  const live = useLiveGame(gameId, guestToken);
  const { submit, rejection, dismissRejection } = live;
  const changeLife = useCallback(
    (seat: number, delta: number) => {
      if (!submit({ type: 'life_changed', payload: { seat, delta } }).ok) showRefused();
    },
    [submit],
  );
  useEffect(() => {
    if (!rejection) return;
    showRefused();
    dismissRejection();
  }, [rejection, dismissRejection]);
  return (
    <section className="table-page" aria-labelledby="page-title">
      <div className="table-bar">
        <h2 id="page-title">Game table</h2>
        {live.state && <p>{phaseText(live.state)}</p>}
        <p role="status">{connectionText(live)}</p>
        <Link to={back.to}>{back.label}</Link>
      </div>
      {live.state && (
        <TableView
          state={live.state}
          mySeat={live.seat}
          role={live.status === 'closed' ? null : live.role}
          onLifeChange={changeLife}
        />
      )}
      <TableAnnouncer confirmed={live.confirmed} />
    </section>
  );
}

/**
 * The live virtual table (S-6.4.1), at `/playgroups/:playgroupId/games/:gameId/table` and, for
 * joiners by code who may have no access to the playgroup, at `/games/:gameId/table` (S-6.2.2).
 * The second one uses this device's guest token when signed out, or with `?as=guest`.
 */
export function GameTablePage() {
  const { playgroupId, gameId = '' } = useParams();
  const { status } = useSession();
  const [params] = useSearchParams();
  const state = useLocation().state as { code?: unknown } | null;
  const found = useGuestSeats((s) => findGuestSeat(s.seats, gameId)?.[1]);
  const guestCode = useGuestSeats((s) => findGuestSeat(s.seats, gameId)?.[0]);
  const asGuest = !playgroupId && (status === 'signed_out' || params.get('as') === 'guest');
  const guestToken = asGuest ? found?.token : undefined;

  useEffect(() => {
    document.title = 'Game table · MTG Stats';
  }, []);

  const code = typeof state?.code === 'string' ? state.code : guestCode;
  const back = playgroupId
    ? { to: `/playgroups/${playgroupId}/games/${gameId}`, label: 'Back to the lobby' }
    : { to: code ? `/join/${encodeURIComponent(code)}` : '/join', label: 'Back to the lobby' };

  // Keyed, so nothing (the announcer included) carries over to another game.
  return <Table key={gameId} gameId={gameId} guestToken={guestToken} back={back} />;
}
