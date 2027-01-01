import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { errorMessage } from '../errors/message';
import { GameHistory } from '../games/history/GameHistory';
import { FILTER_NAMES } from '../games/history/filters';
import { NewGameForm } from '../games/NewGameForm';
import { useActivePlaygroup } from '../playgroups/useActivePlaygroup';

function NewGame({ playgroupId, name }: { playgroupId: string; name: string }) {
  const [open, setOpen] = useState(false);
  return (
    <section aria-labelledby="new-game-title">
      <h3 id="new-game-title">New game in {name}</h3>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          setOpen((current) => !current);
        }}
      >
        New game
      </button>
      {open ? <NewGameForm playgroupId={playgroupId} /> : null}
    </section>
  );
}

/** Filters name players and decks of one playgroup: drop them when the active one changes. */
function useClearFiltersOnSwitch(playgroupId: string | undefined) {
  const [, setParams] = useSearchParams();
  const previous = useRef(playgroupId);
  useEffect(() => {
    const before = previous.current;
    if (playgroupId === undefined) return;
    previous.current = playgroupId;
    if (before === undefined || before === playgroupId) return;
    setParams(
      (current) => {
        for (const name of FILTER_NAMES) current.delete(name);
        return current;
      },
      { replace: true },
    );
  }, [playgroupId, setParams]);
}

/** `/games`: start or join a game, and browse the active playgroup's past ones (S-7.3.2). */
export function GamesPage() {
  const { status, active, error, retry } = useActivePlaygroup();
  useClearFiltersOnSwitch(active?.id);

  useEffect(() => {
    document.title = 'Games · MTG Stats';
  }, []);

  return (
    <section aria-labelledby="page-title">
      <h2 id="page-title">Games</h2>
      <p>
        <Link to="/join">Join a game with a code</Link>
      </p>
      {status === 'loading' ? <p role="status">Loading your playgroup…</p> : null}
      {status === 'error' ? (
        <p role="alert">
          {errorMessage(error)}{' '}
          <button type="button" onClick={retry}>
            Retry
          </button>
        </p>
      ) : null}
      {status === 'ready' && !active ? (
        <p>
          <Link to="/playgroups">Create or join a playgroup</Link> to start and browse games.
        </p>
      ) : null}
      {active ? (
        <>
          <NewGame key={`new-${active.id}`} playgroupId={active.id} name={active.name} />
          <GameHistory key={`history-${active.id}`} playgroupId={active.id} />
        </>
      ) : null}
    </section>
  );
}
