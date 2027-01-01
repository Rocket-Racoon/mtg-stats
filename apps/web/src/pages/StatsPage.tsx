import { useEffect, useState, type KeyboardEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { usePlaygroups } from '@mtg-stats/api-client';
import { errorMessage } from '../errors/message';
import { useActivePlaygroup } from '../playgroups/useActivePlaygroup';
import { useFetchAllPages } from '../playgroups/useAllPages';
import { useClearParamsOnSwitch } from '../playgroups/useClearParamsOnSwitch';
import { StatsFilters } from '../stats/StatsFilters';
import { GROUPS, PLAYGROUP_PARAMS, queryFrom, viewFrom } from '../stats/view';
import { WinRateTable } from '../stats/WinRateTable';
import { browserTimeZone } from '../ui/dates';

/** Arrow, Home and End keys move between tabs and select them. */
function tabTarget(key: string, index: number): number | null {
  const last = GROUPS.length - 1;
  if (key === 'ArrowRight') return index === last ? 0 : index + 1;
  if (key === 'ArrowLeft') return index === 0 ? last : index - 1;
  if (key === 'Home') return 0;
  if (key === 'End') return last;
  return null;
}

/** `/stats`: win rates by player, deck and commander (S-7.1.4), with the view kept in the URL. */
export function StatsPage() {
  const { status, active, playgroups, error, retry } = useActivePlaygroup();
  // The picker offers every playgroup, not only the first page.
  useFetchAllPages(usePlaygroups());
  useClearParamsOnSwitch(active?.id, PLAYGROUP_PARAMS);
  const [params, setParams] = useSearchParams();
  const [tz] = useState(browserTimeZone);
  const view = viewFrom(params);
  const playgroupId = view.playgroupId ?? active?.id;

  useEffect(() => {
    document.title = 'Stats · MTG Stats';
  }, []);

  const change = (changes: Record<string, string>) => {
    const next = new URLSearchParams(params);
    for (const [name, value] of Object.entries(changes)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    setParams(next, { replace: true });
  };
  const select = (group: string) => {
    change({ by: group === 'player' ? '' : group });
  };
  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const target = tabTarget(event.key, index);
    const next = target === null ? undefined : GROUPS[target];
    if (!next) return;
    event.preventDefault();
    select(next.id);
    document.getElementById(`stats-tab-${next.id}`)?.focus();
  };

  return (
    <section aria-labelledby="page-title">
      <h2 id="page-title">Stats</h2>
      {status === 'loading' && !playgroupId ? <p role="status">Loading your playgroup…</p> : null}
      {status === 'error' ? (
        <p role="alert">
          {errorMessage(error)}{' '}
          <button type="button" onClick={retry}>
            Retry
          </button>
        </p>
      ) : null}
      {status === 'ready' && !playgroupId ? (
        <p>
          <Link to="/playgroups">Create or join a playgroup</Link> to see stats.
        </p>
      ) : null}
      {playgroupId ? (
        <>
          <StatsFilters
            view={view}
            playgroupId={playgroupId}
            playgroups={playgroups}
            onChange={change}
          />
          <div role="tablist" aria-label="Group stats by" className="stats-tabs">
            {GROUPS.map(({ id, label }, index) => (
              <button
                key={id}
                id={`stats-tab-${id}`}
                type="button"
                role="tab"
                aria-selected={id === view.group}
                aria-controls="stats-panel"
                tabIndex={id === view.group ? 0 : -1}
                onClick={() => {
                  select(id);
                }}
                onKeyDown={(event) => {
                  onTabKey(event, index);
                }}
              >
                {label}
              </button>
            ))}
          </div>
          <div id="stats-panel" role="tabpanel" aria-labelledby={`stats-tab-${view.group}`}>
            <WinRateTable
              key={`${playgroupId}:${view.group}`}
              playgroupId={playgroupId}
              query={queryFrom(view, tz)}
              column={view.column}
              onSort={(column) => {
                change({ sort: column === 'win_rate' ? '' : column });
              }}
            />
          </div>
        </>
      ) : null}
    </section>
  );
}
