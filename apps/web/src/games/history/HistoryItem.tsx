import type { GameHistoryItem } from '@mtg-stats/api-client';

type Seat = GameHistoryItem['seats'][number];

/** The server's calendar day (already in the requested zone), without shifting it again. */
function formatDay(day: string): string {
  const [year = 0, month = 1, date = 1] = day.split('-').map(Number);
  return new Date(year, month - 1, date).toLocaleDateString(undefined, { dateStyle: 'medium' });
}

const nameOf = (seat: Seat) => seat.player.display_name || `Seat ${String(seat.seat)}`;

function outcome(game: GameHistoryItem): string {
  if (game.no_winner) {
    const drawn = game.seats.filter((seat) => seat.result === 'draw').map(nameOf);
    return drawn.length > 0 ? `Draw: ${drawn.join(', ')}` : 'Draw';
  }
  const winner = game.seats.find((seat) => seat.result === 'win');
  return winner ? `Winner: ${nameOf(winner)}` : 'Winner unknown';
}

/** One finished game. It does not open a replay yet: that page is S-7.3.3. */
export function HistoryItem({ game }: { game: GameHistoryItem }) {
  const headingId = `history-${game.game_id}`;
  return (
    <li>
      <article aria-labelledby={headingId}>
        <h4 id={headingId}>
          <time dateTime={game.date}>{formatDay(game.date)}</time>: {outcome(game)}
        </h4>
        {game.amended ? (
          <p>
            <strong>Amended</strong>
          </p>
        ) : null}
        <p>
          Players: {game.pod_size} · Rounds: {game.rounds}
        </p>
        <ul aria-label="Commanders">
          {game.seats.map((seat) => (
            <li key={seat.seat}>
              {nameOf(seat)}:{' '}
              {seat.commanders.map((commander) => commander.name).join(' / ') || 'No commander'}
            </li>
          ))}
        </ul>
      </article>
    </li>
  );
}
