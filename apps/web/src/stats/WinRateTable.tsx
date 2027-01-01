import { useEffect, useRef } from 'react';
import { useWinRates, type WinRateQuery, type WinRateRow } from '@mtg-stats/api-client';
import { errorMessage, errorRequestId } from '../errors/message';
import { itemsOf } from '../playgroups/useActivePlaygroup';
import { useFetchAllPages } from '../playgroups/useAllPages';
import { COLUMNS, type Column } from './view';

const percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 });

function Row({ row }: { row: WinRateRow }) {
  return (
    <tr>
      <th scope="row">
        {row.name}
        {row.is_guest ? <span className="stats-label">Guest</span> : null}
        {row.is_former_member ? <span className="stats-label">Former member</span> : null}
      </th>
      <td>{row.games === 1 ? '1 game' : `${String(row.games)} games`}</td>
      <td>{row.wins}</td>
      <td>{row.draws}</td>
      <td>{percent.format(row.win_rate)}</td>
    </tr>
  );
}

/** One tab's rows (S-7.1.4): sortable headers and "Load more". */
export function WinRateTable({
  playgroupId,
  query,
  column,
  onSort,
}: {
  playgroupId: string;
  query: WinRateQuery;
  column: Column;
  onSort: (column: Column) => void;
}) {
  const rates = useWinRates(playgroupId, query);
  const { hasNextPage, isFetching, isError, fetchNextPage } = rates;
  // Sorting by wins or draws is only right over every row, so the remaining pages are fetched.
  const local = column === 'wins' || column === 'draws';
  useFetchAllPages({ ...rates, hasNextPage: local && hasNextPage });

  const rows = rates.data?.pages.flatMap(itemsOf) ?? [];
  if (local) rows.sort((a, b) => b[column] - a[column]);
  const timeZone = rates.data?.pages[0]?.time_zone;

  // "Load more" disappears with the last page: a keyboard user on it is moved to the message.
  const buttonRef = useRef<HTMLButtonElement>(null);
  const endRef = useRef<HTMLParagraphElement>(null);
  const onButton = useRef(false);
  const loadMore = () => {
    onButton.current = document.activeElement === buttonRef.current;
    void fetchNextPage({ cancelRefetch: false });
  };
  const allLoaded = (rates.data?.pages.length ?? 0) > 1 && !hasNextPage;
  useEffect(() => {
    if (allLoaded && onButton.current && document.activeElement === document.body) {
      endRef.current?.focus();
    }
  }, [allLoaded]);

  // "Retry" goes away once it works: a keyboard user on it is moved to the results.
  const resultsRef = useRef<HTMLDivElement>(null);
  const retried = useRef(false);
  useEffect(() => {
    if (!retried.current || !rates.isSuccess || isFetching) return;
    retried.current = false;
    if (document.activeElement === document.body) resultsRef.current?.focus();
  }, [rates.isSuccess, isFetching]);

  const empty = rates.data !== undefined && rows.length === 0 && !hasNextPage;
  const requestId = errorRequestId(rates.error);

  return (
    <div ref={resultsRef} tabIndex={-1}>
      {empty ? (
        <p role="status">
          No games match these filters. Only finished games with saved results are counted.
        </p>
      ) : (
        <div className="stats-scroll">
          <table className="stats-table">
            <caption>Win rates{timeZone ? ` (dates in ${timeZone})` : ''}</caption>
            <thead>
              <tr>
                {COLUMNS.map(({ id, label }) => (
                  <th
                    key={id}
                    scope="col"
                    aria-sort={
                      id === column ? (id === 'name' ? 'ascending' : 'descending') : undefined
                    }
                  >
                    <button
                      type="button"
                      onClick={() => {
                        onSort(id);
                      }}
                    >
                      {label}
                      {id === column ? (
                        <span aria-hidden="true">{id === 'name' ? ' ▲' : ' ▼'}</span>
                      ) : null}
                    </button>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <Row key={row.id} row={row} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rates.isPending ? <p role="status">Loading stats…</p> : null}
      {local && hasNextPage && !isError ? <p role="status">Loading all rows to sort…</p> : null}
      {isError ? (
        <p role="alert">
          {errorMessage(rates.error)}
          {requestId ? ` (request ${requestId})` : ''}{' '}
          <button
            type="button"
            onClick={() => {
              retried.current = true;
              if (rates.isFetchNextPageError) loadMore();
              else void rates.refetch();
            }}
          >
            Retry
          </button>
        </p>
      ) : null}
      {!local && hasNextPage && !isError ? (
        <button ref={buttonRef} type="button" aria-disabled={isFetching} onClick={loadMore}>
          {rates.isFetchingNextPage ? 'Loading…' : 'Load more'}
        </button>
      ) : null}
      <p ref={endRef} role="status" tabIndex={-1}>
        {allLoaded ? 'All rows loaded.' : ''}
      </p>
    </div>
  );
}
