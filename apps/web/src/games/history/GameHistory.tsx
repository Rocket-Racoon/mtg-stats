import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router';
import { useGameHistory, usePlaygroupPlayers } from '@mtg-stats/api-client';
import { errorMessage, errorRequestId } from '../../errors/message';
import { useFetchAllPages } from '../../playgroups/useAllPages';
import { itemsOf } from '../../playgroups/useActivePlaygroup';
import { browserTimeZone } from '../../ui/dates';
import { FILTER_NAMES, filtersFrom, type FilterName } from './filters';
import { HistoryFilters } from './HistoryFilters';
import { HistoryItem } from './HistoryItem';

/** Calls `onReach` when the marker scrolls into view. The button covers browsers without it. */
function EndMarker({ onReach }: { onReach: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) onReach();
    });
    observer.observe(ref.current);
    return () => {
      observer.disconnect();
    };
  }, [onReach]);
  return <div ref={ref} aria-hidden="true" />;
}

/** The playgroup's past games (S-7.3.2), with the filters kept in the URL. */
export function GameHistory({ playgroupId }: { playgroupId: string }) {
  const [params, setParams] = useSearchParams();
  const [tz] = useState(browserTimeZone);
  // Closed by default; a link that carries filters shows them.
  const [showFilters, setShowFilters] = useState(() =>
    FILTER_NAMES.some((name) => params.has(name)),
  );
  const filters = filtersFrom(params, tz);
  const history = useGameHistory(playgroupId, filters);
  // The picker choices: without filters this is the same cache entry as the list.
  const unfiltered = useGameHistory(playgroupId, { tz });
  const players = usePlaygroupPlayers(playgroupId);
  useFetchAllPages(players);

  const games = history.data?.pages.flatMap(itemsOf) ?? [];
  const { hasNextPage, isFetching, isError, fetchNextPage } = history;

  const setFilter = (name: FilterName, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next, { replace: true });
  };
  const clear = () => {
    const next = new URLSearchParams(params);
    for (const name of FILTER_NAMES) next.delete(name);
    setParams(next, { replace: true });
  };
  // "Load more" disappears with the last page: a keyboard user on it is moved to the message.
  const buttonRef = useRef<HTMLButtonElement>(null);
  const endRef = useRef<HTMLParagraphElement>(null);
  const onButton = useRef(false);
  const loadMore = () => {
    onButton.current = document.activeElement === buttonRef.current;
    void fetchNextPage({ cancelRefetch: false });
  };
  const allLoaded = (history.data?.pages.length ?? 0) > 1 && !hasNextPage;
  useEffect(() => {
    if (allLoaded && onButton.current && document.activeElement === document.body) {
      endRef.current?.focus();
    }
  }, [allLoaded]);

  const requestId = errorRequestId(history.error);

  return (
    <section aria-labelledby="history-title">
      <h3 id="history-title">History</h3>
      <button
        type="button"
        aria-expanded={showFilters}
        onClick={() => {
          setShowFilters((current) => !current);
        }}
      >
        Filters
      </button>
      {showFilters ? (
        <HistoryFilters
          params={params}
          filters={filters}
          games={[...(unfiltered.data?.pages.flatMap(itemsOf) ?? []), ...games]}
          roster={players.data?.pages.flatMap(itemsOf) ?? []}
          onChange={setFilter}
          onClear={clear}
        />
      ) : null}
      {games.length > 0 ? (
        <ul className="history-list" aria-label="Past games">
          {games.map((game) => (
            <HistoryItem key={game.game_id} game={game} />
          ))}
        </ul>
      ) : null}
      {history.isPending ? <p role="status">Loading games…</p> : null}
      {history.data && games.length === 0 && !hasNextPage ? (
        <p role="status">No games found.</p>
      ) : null}
      {isError ? (
        <p role="alert">
          {errorMessage(history.error)}
          {requestId ? ` (request ${requestId})` : ''}{' '}
          <button
            type="button"
            onClick={() => {
              if (history.isFetchNextPageError) loadMore();
              else void history.refetch();
            }}
          >
            Retry
          </button>
        </p>
      ) : null}
      {hasNextPage && !isError ? (
        <>
          <button ref={buttonRef} type="button" aria-disabled={isFetching} onClick={loadMore}>
            {history.isFetchingNextPage ? 'Loading…' : 'Load more'}
          </button>
          {/* Keyed by the page count, so a marker still in view asks for the next page too. */}
          {!isFetching ? <EndMarker key={history.data?.pages.length} onReach={loadMore} /> : null}
        </>
      ) : null}
      <p ref={endRef} role="status" tabIndex={-1}>
        {allLoaded ? 'All games loaded.' : ''}
      </p>
    </section>
  );
}
