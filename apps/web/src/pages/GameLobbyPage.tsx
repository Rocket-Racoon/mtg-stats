import { useEffect } from 'react';
import { Link, useParams } from 'react-router';
import { useCreatedGame } from '@mtg-stats/api-client';
import { LiveLobby } from '../games/LiveLobby';

/**
 * `/playgroups/:playgroupId/games/:gameId`: the lobby (S-6.2.5, S-6.2.6). The seats and settings
 * come live over the socket. The join code comes from creating the game: there is no endpoint to
 * read a game yet, so after a reload it can't be shown.
 */
export function GameLobbyPage() {
  const { playgroupId = '', gameId = '' } = useParams();
  const code = useCreatedGame(playgroupId, gameId)?.short_code;

  useEffect(() => {
    document.title = 'Game lobby · MTG Stats';
  }, []);

  return (
    <section aria-labelledby="page-title">
      <h2 id="page-title">Game lobby</h2>
      {code ? (
        <>
          <p>
            Game code: <strong>{code}</strong>
          </p>
          <p>
            {/* A route, not a shareable URL: those are only built by the API (S-1.6.7). */}
            Others join at <Link to={`/join/${encodeURIComponent(code)}`}>/join/{code}</Link>
          </p>
        </>
      ) : (
        <p>The join code can&apos;t be shown after a reload.</p>
      )}
      <LiveLobby
        key={gameId}
        gameId={gameId}
        playgroupId={playgroupId}
        code={code}
        showHeading={false}
      />
      <p>
        <Link to={`/playgroups/${playgroupId}`}>Back to the playgroup</Link>
      </p>
    </section>
  );
}
