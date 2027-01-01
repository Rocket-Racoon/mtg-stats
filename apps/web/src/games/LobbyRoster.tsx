import type { PresenceEntry, Seat } from '@mtg-stats/game-core';
import { usePlaygroupPlayers } from '@mtg-stats/api-client';
import { useEffect, useRef, type ReactNode } from 'react';
import { useFetchAllPages } from '../playgroups/useAllPages';

function deckText(seat: Seat): string {
  const names = seat.commanders.map((commander) => commander.name).filter(Boolean);
  if (names.length > 0) return `Commanders: ${names.join(' + ')}`;
  return seat.deck_version_id ? 'Deck chosen' : 'No deck';
}

/**
 * The ids of the playgroup's guests, from its roster: the game state does not say who is a guest.
 * A seated player the roster does not know (a guest who just joined) reloads it once.
 */
export function PlaygroupGuestIds({
  playgroupId,
  playerIds,
  children,
}: {
  playgroupId: string;
  playerIds: readonly string[];
  children: (guestIds: ReadonlySet<string>) => ReactNode;
}) {
  const players = usePlaygroupPlayers(playgroupId);
  useFetchAllPages(players);
  const roster = players.data?.pages.flatMap((page) => page.items) ?? [];
  const known = new Set(roster.map((player) => player.id));
  const unknown =
    players.data && !players.hasNextPage ? playerIds.filter((id) => !known.has(id)).join(' ') : '';
  const asked = useRef('');
  const { refetch } = players;
  useEffect(() => {
    if (!unknown || unknown === asked.current) return;
    asked.current = unknown;
    void refetch();
  }, [unknown, refetch]);
  return children(new Set(roster.filter((player) => player.is_guest).map((player) => player.id)));
}

/** The seats of a game: name, guest badge, deck or commanders and connection (S-6.2.5). */
export function LobbyRoster({
  seats,
  presence,
  isMine,
  isGuest,
  canRemove,
  onRemove,
}: {
  seats: readonly Seat[];
  presence: readonly PresenceEntry[];
  isMine: (seat: Seat) => boolean;
  isGuest: (seat: Seat) => boolean;
  canRemove: (seat: Seat) => boolean;
  onRemove: (seat: number) => void;
}) {
  if (seats.length === 0) return <p>No one is seated yet.</p>;
  return (
    <ul aria-label="Seats">
      {seats.map((seat) => {
        const connected = presence.some((entry) => entry.player_id === seat.player_id);
        return (
          <li key={seat.seat}>
            <span>
              Seat {seat.seat}: {seat.name}
              {isMine(seat) ? ' (you)' : ''}
            </span>
            {isGuest(seat) ? <span> · Guest</span> : null}
            <span> · {deckText(seat)}</span>
            <span>
              {' · '}
              <span aria-hidden="true">{connected ? '● ' : '○ '}</span>
              {connected ? 'Connected' : 'Not connected'}
            </span>
            {canRemove(seat) ? (
              <>
                {' '}
                <button
                  type="button"
                  aria-label={isMine(seat) ? 'Leave' : `Remove ${seat.name}`}
                  onClick={() => {
                    onRemove(seat.seat);
                  }}
                >
                  {isMine(seat) ? 'Leave' : 'Remove'}
                </button>
              </>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}
