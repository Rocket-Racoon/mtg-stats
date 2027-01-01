import {
  canConcede,
  canDealFrom,
  canPassTurn,
  type GameState,
  type LocalEvent,
} from '@mtg-stats/game-core';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router';
import { EndGameDialog } from '../games/results/EndGameDialog';
import { FinalResults, PendingResults } from '../games/results/EndOfGame';
import { DamageDialog, type DamageRequest } from '../games/table/DamageDialog';
import { GroupDrainDialog } from '../games/table/GroupDrainDialog';
import { damageEvent, rememberAmount, sourceKey, type Damage } from '../games/table/damage';
import { TableAnnouncer, TableView } from '../games/table/TableView';
import { TurnBar } from '../games/table/TurnBar';
import { seatName } from '../games/table/seat-info';
import { RecentActions } from '../games/table/RecentActions';
import { useUndo } from '../games/table/useUndo';
import { useConnectionNotice } from '../games/useConnectionNotice';
import { findGuestSeat, useGuestSeats } from '../games/guest-seats';
import { useLiveGame, type LiveGame } from '../games/useLiveGame';
import { useSession } from '../session/session';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { useToastStore } from '../ui/toasts';

const showRefused = () => useToastStore.getState().push('error', 'A change was not accepted.');

/** What to say instead of the turn bar, which is shown while the game is `active`. */
function phaseText(state: GameState): string | null {
  if (state.phase === 'lobby') return 'In the lobby. The game has not started.';
  if (state.phase === 'active') return null;
  if (state.phase === 'ending') return 'The game is ending.';
  if (state.phase === 'abandoned') return 'The game was abandoned.';
  const winner = state.seats.find((s) => s.seat === state.winner_seat);
  return winner ? `Game finished. Winner: ${seatName(winner)}` : 'Game finished.';
}

/** What to say about the connection; empty while it is fine. */
function connectionText({ status, closeCode, state }: LiveGame, notice: string): string {
  if (status === 'online') return '';
  if (status === 'closed') {
    if (closeCode === 4403) return "You can't watch this game.";
    if (closeCode === 4404) return 'This game does not exist.';
    return 'Disconnected from the game.';
  }
  return state ? notice : 'Connecting to the game…';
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
  const [endOpen, setEndOpen] = useState(false);
  const [showTable, setShowTable] = useState(false);
  const notice = useConnectionNotice(live);
  const [concedeSeat, setConcedeSeat] = useState<number | null>(null);
  const concedeFocusRef = useRef<HTMLElement | null>(null);
  const [deal, setDeal] = useState<DamageRequest | null>(null);
  const dealFocusRef = useRef<HTMLElement | null>(null);
  const [drainSeat, setDrainSeat] = useState<number | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  // The end of the game follows what the server has stored, not an optimistic change (S-6.7.1).
  const phase = live.confirmed?.phase;
  const over = phase === 'ending' || phase === 'finished';
  const isHost = live.role === 'host' && live.status !== 'closed';
  const [recentOpen, setRecentOpen] = useState(false);
  const recentRef = useRef<HTMLButtonElement>(null);
  // Left `active`: the dialog must not come back when a revert reopens the game.
  if (endOpen && phase !== 'active') setEndOpen(false);
  if (showTable && !over) setShowTable(false);
  const role = live.status === 'closed' ? null : live.role;
  // Closed once it can no longer be done: eliminated meanwhile, game over or disconnected for good.
  if (
    concedeSeat !== null &&
    !(live.state && canConcede(live.state, role, live.seat, concedeSeat))
  ) {
    setConcedeSeat(null);
  }
  // Closed once the source or the chosen target can no longer take part.
  if (
    deal !== null &&
    !(
      live.state &&
      canDealFrom(live.state, role, live.seat, deal.source) &&
      !live.state.seats.some((s) => s.seat === deal.target && s.elimination_reason !== null)
    )
  ) {
    setDeal(null);
  }
  if (drainSeat !== null && !(live.state && canDealFrom(live.state, role, live.seat, drainSeat))) {
    setDrainSeat(null);
  }
  const askToDrain = useCallback((source: number, opener: HTMLElement | null) => {
    dealFocusRef.current = opener;
    setDrainSeat(source);
  }, []);
  const askToDeal = useCallback((request: DamageRequest, opener: HTMLElement | null) => {
    dealFocusRef.current = opener;
    setDeal(request);
  }, []);
  const dealDamage = (damage: Damage) => {
    setDeal(null);
    if (!submit(damageEvent(damage)).ok) showRefused();
    else rememberAmount(sourceKey(gameId, damage), damage.amount);
  };
  const send = useCallback(
    (event: LocalEvent) => {
      if (!submit(event).ok) showRefused();
    },
    [submit],
  );
  const changeLife = useCallback(
    (seat: number, delta: number) => send({ type: 'life_changed', payload: { seat, delta } }),
    [send],
  );
  const askToConcede = useCallback((seat: number, opener: HTMLElement | null) => {
    concedeFocusRef.current = opener;
    setConcedeSeat(seat);
  }, []);
  const dialogOpen = endOpen || deal !== null || drainSeat !== null || concedeSeat !== null;
  const undo = useUndo(live, role, dialogOpen, showRefused);
  const { refusalOf } = undo;
  useEffect(() => {
    if (!rejection) return;
    const text = refusalOf(rejection);
    if (text) useToastStore.getState().push('error', text);
    else showRefused();
    dismissRejection();
  }, [rejection, dismissRejection, refusalOf]);
  return (
    <section className="table-page" aria-labelledby="page-title">
      <div className="table-bar">
        <h2 id="page-title" ref={headingRef} tabIndex={-1}>
          Game table
        </h2>
        {/* Before everything that comes and goes, so neither button ever moves. */}
        {role !== 'spectator' && (
          <button
            type="button"
            className="undo-button"
            aria-keyshortcuts="Control+Z Meta+Z"
            aria-disabled={!undo.available}
            onClick={undo.run}
          >
            Undo
          </button>
        )}
        <button
          ref={recentRef}
          type="button"
          className="recent-toggle"
          aria-expanded={recentOpen}
          onClick={() => setRecentOpen(!recentOpen)}
        >
          Recent actions
        </button>
        {live.state && phaseText(live.state) && <p>{phaseText(live.state)}</p>}
        {live.state?.phase === 'active' && (
          <TurnBar
            state={live.state}
            canPass={canPassTurn(live.state, role, live.seat)}
            // One pass at a time: a double click must not skip a player.
            passing={live.state.turn !== live.confirmed?.turn}
            onPassTurn={() => {
              if (!submit({ type: 'turn_passed', payload: {} }).ok) showRefused();
            }}
          />
        )}
        <p role="status">{connectionText(live, notice)}</p>
        {phase === 'ending' && (
          <p className="ending-banner">
            <strong>
              {live.role === 'host' ? 'Game over — review results' : 'Waiting for host to confirm'}
            </strong>
          </p>
        )}
        {isHost && phase === 'active' && (
          <button type="button" onClick={() => setEndOpen(true)}>
            End game
          </button>
        )}
        {over && (
          <button type="button" onClick={() => setShowTable(!showTable)}>
            {showTable ? 'Show the results' : 'Show the table'}
          </button>
        )}
        <Link to={back.to}>{back.label}</Link>
      </div>
      {live.state && (
        // Both stay mounted, so a look at the table does not lose the host's edits.
        <>
          <div className="table-view" hidden={over && !showTable}>
            <TableView
              state={live.state}
              mySeat={live.seat}
              role={role}
              onLifeChange={changeLife}
              onConcede={askToConcede}
              onDeal={askToDeal}
              onDrain={askToDrain}
              onSend={send}
            />
          </div>
          {over && (
            <div className="results" hidden={showTable}>
              {phase === 'ending' ? (
                <PendingResults
                  gameId={gameId}
                  guestToken={guestToken}
                  live={live}
                  onRefused={showRefused}
                />
              ) : (
                <FinalResults gameId={gameId} guestToken={guestToken} />
              )}
            </div>
          )}
        </>
      )}
      {endOpen && phase === 'active' && live.state && (
        <EndGameDialog
          state={live.state}
          onCancel={() => setEndOpen(false)}
          onSubmit={(payload) => {
            setEndOpen(false);
            if (!submit({ type: 'game_end_requested', payload }).ok) showRefused();
          }}
        />
      )}
      {deal !== null && live.state && (
        <DamageDialog
          gameId={gameId}
          state={live.state}
          request={deal}
          returnFocusRef={dealFocusRef}
          onCancel={() => setDeal(null)}
          onConfirm={dealDamage}
        />
      )}
      {drainSeat !== null && live.state && (
        <GroupDrainDialog
          state={live.state}
          source={drainSeat}
          isMine={live.seat === drainSeat}
          returnFocusRef={dealFocusRef}
          onCancel={() => setDrainSeat(null)}
          onConfirm={(event) => {
            setDrainSeat(null);
            send(event);
          }}
        />
      )}
      {concedeSeat !== null && (
        <ConfirmDialog
          title="Concede the game?"
          confirmLabel="Concede"
          returnFocusRef={concedeFocusRef}
          onCancel={() => setConcedeSeat(null)}
          onConfirm={() => {
            // The seat menu goes away with the seat, so the focus needs another home.
            concedeFocusRef.current = headingRef.current;
            setConcedeSeat(null);
            if (!submit({ type: 'player_conceded', payload: { seat: concedeSeat } }).ok) {
              showRefused();
            }
          }}
        >
          <p>You will be eliminated from this game.</p>
        </ConfirmDialog>
      )}
      {recentOpen && (
        <RecentActions
          live={live}
          who={undo.who}
          busy={live.pendingCount > 0}
          onRevert={undo.revert}
          onClose={() => {
            setRecentOpen(false);
            recentRef.current?.focus();
          }}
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
