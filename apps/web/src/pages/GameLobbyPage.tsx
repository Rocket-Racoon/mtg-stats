import { useEffect } from 'react';
import { Link, useParams } from 'react-router';
import { useCreatedGame } from '@mtg-stats/api-client';

const TRUST_LABEL = { casual: 'Casual', strict: 'Strict' } as const;

/**
 * `/playgroups/:playgroupId/games/:gameId`: a minimal lobby (S-6.2.1). It shows what creating the
 * game returned; there is no endpoint to read a game yet, so after a reload it has nothing to show.
 */
export function GameLobbyPage() {
  const { playgroupId = '', gameId = '' } = useParams();
  const game = useCreatedGame(playgroupId, gameId);

  useEffect(() => {
    document.title = 'Game lobby · MTG Stats';
  }, []);

  return (
    <section aria-labelledby="page-title">
      <h2 id="page-title">Game lobby</h2>
      {game ? (
        <>
          <p>
            Game code: <strong>{game.short_code}</strong>
          </p>
          <h3>Settings</h3>
          <ul>
            <li>Starting life: {game.starting_life}</li>
            <li>Commander damage to lose: {game.commander_damage_threshold}</li>
            <li>Poison counters to lose: {game.poison_threshold}</li>
            <li>Trust mode: {TRUST_LABEL[game.trust_mode]}</li>
          </ul>
          <h3>Seats</h3>
          {game.seats.length === 0 ? (
            <p>No one is seated yet.</p>
          ) : (
            <ul>
              {game.seats.map((seat) => (
                <li key={seat.seat}>
                  Seat {seat.seat}: {seat.name}
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <p>This game&apos;s details can&apos;t be loaded yet.</p>
      )}
      <p>
        <Link to={`/playgroups/${playgroupId}/games/${gameId}/table`}>Open the table</Link>
      </p>
      <p>
        <Link to={`/playgroups/${playgroupId}`}>Back to the playgroup</Link>
      </p>
    </section>
  );
}
