import type { GameSummary } from '@mtg-stats/api-client';
import type { EventPayloads, WinCondition } from '@mtg-stats/game-core';

export const CONDITION_LABEL: Record<WinCondition, string> = {
  combat_damage: 'Combat damage',
  commander_damage: 'Commander damage',
  combo: 'Combo',
  alternate_win: 'Alternate win',
  poison: 'Poison',
  mill: 'Mill',
  life_drain: 'Life drain',
  concession: 'Concession',
  last_standing: 'Last player standing',
  other: 'Other',
};

/** The largest `round_count` the reducers accept (CONTRACT.md 4.10). */
export const MAX_ROUNDS = 2 ** 31 - 1;

/**
 * One line of the placements list. `tied` belongs to the position, not to the player: moving a
 * player keeps the shape of the ranking (1, 2, 3, 3) and puts them at another place in it.
 */
export interface Row {
  seat: number;
  tied: boolean;
}

/** What the host may edit before confirming (S-6.7.3). */
export interface Draft {
  noWinner: boolean;
  winCondition: WinCondition | null;
  note: string;
  /** As typed. */
  rounds: string;
  rows: Row[];
}

export function draftOf(summary: GameSummary): Draft {
  const seats = [...summary.seats].sort((a, b) => a.placement - b.placement || a.seat - b.seat);
  return {
    noWinner: summary.no_winner,
    winCondition: summary.win_condition,
    note: summary.win_condition_note,
    rounds: String(summary.round_count),
    rows: seats.map((s, i) => ({
      seat: s.seat,
      tied: i > 0 && seats[i - 1]!.placement === s.placement,
    })),
  };
}

/** Competition ranking: a tied row takes the place above, any other its own position. */
export function placements(rows: readonly Row[]): number[] {
  const out: number[] = [];
  rows.forEach((row, i) => out.push(row.tied && i > 0 ? out[i - 1]! : i + 1));
  return out;
}

export function placementOf(rows: readonly Row[], seat: number): number {
  return placements(rows)[rows.findIndex((r) => r.seat === seat)] ?? 0;
}

export function moveRow(rows: readonly Row[], from: number, to: number): Row[] {
  const seats = rows.map((r) => r.seat);
  const [moved] = seats.splice(from, 1);
  if (moved === undefined || to < 0 || to >= rows.length) return [...rows];
  seats.splice(to, 0, moved);
  return rows.map((row, i) => ({ seat: seats[i]!, tied: row.tied }));
}

/** The only seat placed 1st, or null when several share it. */
export function soleFirst(rows: readonly Row[]): number | null {
  return rows[0] && !rows[1]?.tied ? rows[0].seat : null;
}

/** Puts `seat` alone in 1st place. */
export function makeWinner(rows: readonly Row[], seat: number): Row[] {
  const from = rows.findIndex((r) => r.seat === seat);
  if (from < 0) return [...rows];
  return moveRow(rows, from, 0).map((row, i) => (i === 1 ? { ...row, tied: false } : row));
}

/** Why the results can't be confirmed (the reducer's rules, CONTRACT.md 4.10); empty when valid. */
export function problems(draft: Draft): string[] {
  const out: string[] = [];
  const first = placements(draft.rows).filter((p) => p === 1).length;
  if (draft.noWinner) {
    if (first < 2) out.push('A draw needs two or more players sharing 1st place.');
  } else {
    if (first !== 1) out.push('With a winner, only one player can be placed 1st.');
    if (!draft.winCondition) out.push('Choose a win condition.');
    if (draft.winCondition === 'other' && !draft.note.trim()) {
      out.push('"Other" needs a note describing the win condition.');
    }
  }
  if (!/^[1-9]\d*$/.test(draft.rounds) || Number(draft.rounds) > MAX_ROUNDS) {
    out.push(`Rounds must be a whole number from 1 to ${MAX_ROUNDS}.`);
  }
  return out;
}

/** The `game_ended` summary of a valid draft. */
export function toSummary(draft: Draft): EventPayloads['game_ended']['summary'] {
  const places = placements(draft.rows);
  return {
    no_winner: draft.noWinner,
    win_condition: draft.noWinner ? null : draft.winCondition,
    win_condition_note: draft.noWinner ? '' : draft.note.trim(),
    round_count: Number(draft.rounds),
    seats: draft.rows.map((row, i) => ({
      seat: row.seat,
      placement: places[i]!,
      result: places[i] !== 1 ? 'loss' : draft.noWinner ? 'draw' : 'win',
    })),
  };
}
