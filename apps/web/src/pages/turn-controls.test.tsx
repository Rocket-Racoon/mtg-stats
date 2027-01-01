// S-6.4.6: turn bar, "Pass turn" and "Concede", through the real route table with a fake socket.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  currentSocket,
  game,
  open,
  out,
  panel,
  remote,
  seat,
  setUpTable,
  submitted,
  tearDownTable,
} from '../test/live-table';

const bar = () => screen.getByRole('region', { name: 'Turn' });
const value = (term: string) => within(bar()).getByText(term).nextElementSibling;
const passButton = () => screen.queryByRole('button', { name: 'Pass turn' });
const menuOf = (name: string) => within(panel(name)).queryByRole('button', { name: 'Seat menu' });
const chooseConcede = (name: string) => {
  fireEvent.click(menuOf(name)!);
  fireEvent.click(screen.getByRole('button', { name: 'Concede' }));
};

beforeEach(setUpTable);
afterEach(tearDownTable);

describe('turn bar', () => {
  it('shows the active player, turn count, individual turn and elapsed time', async () => {
    await open();
    expect(value('Active player')).toHaveTextContent('Ana');
    expect(value('Turn count (rounds)')).toHaveTextContent('2');
    expect(value('Individual turn')).toHaveTextContent('4');
    expect(value('Elapsed')).toHaveTextContent('1:05');
    act(() => vi.advanceTimersByTime(3600_000));
    expect(value('Elapsed')).toHaveTextContent('1:01:05');
  });

  it('is not shown before the game starts', async () => {
    await open(game({ phase: 'lobby', active_seat: null, first_seat: null, started_at: null }));
    expect(screen.queryByRole('region', { name: 'Turn' })).not.toBeInTheDocument();
    expect(passButton()).not.toBeInTheDocument();
  });

  it('follows a pass made on another client', async () => {
    await open(game({ active_seat: 3, turn: 6 }), 'player', 2);
    remote(2, 'turn_passed', {});
    expect(value('Active player')).toHaveTextContent('Ana');
    expect(value('Turn count (rounds)')).toHaveTextContent('3');
    expect(value('Individual turn')).toHaveTextContent('7');
    expect(panel('Ana')).toHaveAttribute('data-active', 'true');
  });
});

describe('pass turn', () => {
  it('records turn_passed and highlights the next surviving seat', async () => {
    const state = game();
    state.seats[1] = seat(2, 'Alice', out);
    await open(state);
    fireEvent.click(passButton()!);
    expect(submitted()).toEqual([{ type: 'turn_passed', payload: {} }]);
    expect(panel('Bo')).toHaveAttribute('data-active', 'true');
    expect(panel('Ana')).toHaveAttribute('data-active', 'false');
    expect(value('Individual turn')).toHaveTextContent('5');
    expect(passButton()).not.toBeInTheDocument();
    expect(bar()).toHaveFocus();
  });

  it('is offered to the host out of turn, and sends one pass until the server answers', async () => {
    await open(game({ active_seat: 2 }), 'host', 1);
    fireEvent.click(passButton()!);
    expect(passButton()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(passButton()!);
    expect(submitted()).toHaveLength(1);
    remote(2, 'turn_passed', {});
    // The stored event is not the one sent here, so the local one is still waiting.
    const [sent] = currentSocket().sent.flatMap((m) => (m.type === 'submit' ? [m.event] : []));
    act(() =>
      currentSocket().receive({ type: 'reject', event_id: sent!.event_id, code: 'forbidden' }),
    );
    expect(passButton()).toHaveAttribute('aria-disabled', 'false');
  });

  it.each([
    ['a player who is not active', 'player' as const, 2],
    ['a spectator', 'spectator' as const, null],
  ])('is not shown to %s', async (_, role, mySeat) => {
    await open(game(), role, mySeat);
    expect(bar()).toBeInTheDocument();
    expect(passButton()).not.toBeInTheDocument();
  });
});

describe('concede', () => {
  it('records player_conceded after the confirmation', async () => {
    await open(game(), 'player', 2);
    chooseConcede('Alice');
    expect(submitted()).toEqual([]);
    const dialog = screen.getByRole('dialog', { name: 'Concede the game?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Concede' }));
    expect(submitted()).toEqual([{ type: 'player_conceded', payload: { seat: 2 } }]);
    expect(panel('Alice')).toHaveAttribute('data-eliminated', 'true');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(menuOf('Alice')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Game table' })).toHaveFocus();
  });

  it.each(['Cancel button', 'Escape'])('sends nothing when cancelled with %s', async (how) => {
    await open();
    chooseConcede('Ana');
    const dialog = screen.getByRole('dialog');
    if (how === 'Escape') fireEvent.keyDown(dialog, { key: 'Escape' });
    else fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    act(() => vi.advanceTimersByTime(10_000));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
    expect(menuOf('Ana')).toHaveFocus();
  });

  it('is only in the own seat menu, which Escape closes', async () => {
    await open(game(), 'host', 2);
    for (const other of ['Ana', 'Bo']) {
      fireEvent.click(menuOf(other)!);
      expect(screen.queryByRole('button', { name: 'Concede' })).not.toBeInTheDocument();
      fireEvent.click(menuOf(other)!);
    }
    const toggle = menuOf('Alice')!;
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(screen.getByRole('button', { name: 'Concede' }), { key: 'Escape' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveFocus();
  });

  it('is not offered to a spectator or an eliminated seat', async () => {
    const state = game();
    state.seats[0] = seat(1, 'Ana', out);
    await open(state);
    expect(menuOf('Ana')).not.toBeInTheDocument();
  });

  it('closes the dialog when the seat is eliminated meanwhile', async () => {
    await open(game(), 'player', 2);
    chooseConcede('Alice');
    remote(2, 'player_conceded', { seat: 2 });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
  });
});
