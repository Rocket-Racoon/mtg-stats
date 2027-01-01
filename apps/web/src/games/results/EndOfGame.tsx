import { ApiError, useGameResult, useGameSummary } from '@mtg-stats/api-client';
import type { LiveGame } from '../useLiveGame';
import { ResultList } from './ResultList';
import { ReviewResults } from './ReviewResults';

function LoadError({ error, retry }: { error: Error; retry: () => void }) {
  return (
    <div role="alert">
      <p>
        The results could not be loaded.
        {error instanceof ApiError && error.requestId ? ` (Request ${error.requestId})` : ''}
      </p>
      <button type="button" onClick={retry}>
        Try again
      </button>
    </div>
  );
}

/** While `ending`: the host reviews, seated players read along (S-6.7.3). */
export function PendingResults({
  gameId,
  guestToken,
  live,
  onRefused,
}: {
  gameId: string;
  guestToken: string | undefined;
  live: LiveGame;
  onRefused: () => void;
}) {
  const isHost = live.role === 'host';
  // Spectators have no summary to read.
  const takesPart = isHost || live.role === 'player';
  const summary = useGameSummary({
    gameId,
    guestToken,
    lastSeq: live.confirmed?.last_seq ?? 0,
    enabled: takesPart,
  });
  if (!takesPart) return null;
  if (!summary.data) {
    return summary.error ? (
      <LoadError error={summary.error} retry={() => void summary.refetch()} />
    ) : (
      <p role="status">Loading the results…</p>
    );
  }
  if (!isHost) {
    return (
      <>
        <h3>Proposed results</h3>
        <ResultList result={summary.data} />
      </>
    );
  }
  return (
    <>
      <h3>Review results</h3>
      <ReviewResults
        summary={summary.data}
        saving={live.state?.phase === 'finished'}
        onConfirm={(confirmed) => {
          if (!live.submit({ type: 'game_ended', payload: { summary: confirmed } }).ok) onRefused();
        }}
      />
    </>
  );
}

/** The final screen of a finished game. */
export function FinalResults({
  gameId,
  guestToken,
}: {
  gameId: string;
  guestToken: string | undefined;
}) {
  const result = useGameResult({ gameId, guestToken, enabled: true });
  return (
    <>
      <h3>Final results</h3>
      {result.data ? (
        <ResultList result={result.data} />
      ) : result.error ? (
        <LoadError error={result.error} retry={() => void result.refetch()} />
      ) : (
        <p role="status">Loading the results…</p>
      )}
    </>
  );
}
