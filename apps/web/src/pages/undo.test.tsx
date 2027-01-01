// S-6.6.3: Undo, Ctrl/Cmd+Z and the recent actions, through the real route table with a fake socket.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  currentSocket,
  game,
  open,
  panel,
  remote,
  seat,
  setUpTable,
  submitted,
  tearDownTable,
} from '../test/live-table';

beforeEach(setUpTable);
afterEach(tearDownTable);

const undo = () => screen.getByRole('button', { name: 'Undo' });
const ctrlZ = (extra: object = {}) =>
  fireEvent.keyDown(document.body, { key: 'z', ctrlKey: true, ...extra });
const add = (name: string) =>
  fireEvent.click(screen.getByRole('button', { name: `Add 1 life to ${name}` }));
const recent = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Recent actions' }));
  return screen.getByRole('region', { name: 'Recent actions' });
};
const rows = (region: HTMLElement) => within(region).queryAllByRole('listitem');
const revertButtons = (region: HTMLElement) =>
  within(region).queryAllByRole('button', { name: /^Revert / });
const reverts = (targetSeq: number) => ({
  type: 'event_reverted',
  payload: { target_seq: targetSeq },
});

/** `remote` events are by player p2, who sits in seat 2 (Alice). */
const play = (count: number, from = 1) => {
  for (let seq = from; seq < from + count; seq += 1) {
    remote(seq, 'life_changed', { seat: 1, delta: -1 });
  }
};
/** A table that has seen its whole log: it opened before the first event. */
async function openWith(count: number, role: 'host' | 'player' = 'player', mySeat = 2) {
  await open(game({ last_seq: 0 }), role, mySeat);
  play(count);
}

describe('Undo', () => {
  it.each([
    ['the button', () => fireEvent.click(undo())],
    ['Ctrl+Z', () => ctrlZ()],
    ['Cmd+Z', () => ctrlZ({ ctrlKey: false, metaKey: true })],
  ])('discards a pending batch with %s and sends nothing', async (_, press) => {
    await openWith(2);
    add('Ana');
    expect(screen.getByRole('button', { name: /^Discard \+1/ })).toBeInTheDocument();
    act(() => void press());
    expect(screen.queryByRole('button', { name: /^Discard/ })).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
  });

  it('reverts my latest event when nothing is pending', async () => {
    await openWith(3);
    ctrlZ();
    expect(submitted()).toEqual([reverts(3)]);
    // Still on its way: a second press must not pick another.
    ctrlZ();
    expect(submitted()).toHaveLength(1);
  });

  it.each(['lobby', 'ending', 'finished'] as const)('ignores Ctrl+Z in phase %s', async (phase) => {
    await open(game({ last_seq: 0, phase }), 'host', 2);
    play(2);
    ctrlZ();
    expect(submitted()).toEqual([]);
  });

  it('ignores a held key', async () => {
    await openWith(2);
    ctrlZ({ repeat: true });
    expect(submitted()).toEqual([]);
  });

  it('does nothing when I have no event', async () => {
    await openWith(2, 'player', 3);
    expect(undo()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(undo());
    expect(submitted()).toEqual([]);
  });

  it.each([
    ['player', 'That is too far back to undo.'],
    ['host', 'That is too far back to undo. Fix the value with a host correction instead.'],
  ] as const)('words an expired window for a %s', async (role, text) => {
    await openWith(2, role);
    fireEvent.click(undo());
    const sent = currentSocket().sent.find((m) => m.type === 'submit')!;
    act(() =>
      currentSocket().receive({
        type: 'reject',
        event_id: (sent as { event: { event_id: string } }).event.event_id,
        code: 'undo_window_expired',
      }),
    );
    expect(screen.getByText(text)).toBeInTheDocument();
  });
});

describe('recent actions', () => {
  it('lists the last 20 events in plain words, newest first', async () => {
    await openWith(24);
    remote(25, 'commander_damage', {
      source_seat: 2,
      commander: 0,
      target_seat: 3,
      amount: 7,
    });
    const region = recent();
    expect(rows(region)).toHaveLength(20);
    expect(rows(region)[0]).toHaveTextContent('Alice → Bo: 7 commander damage (Commander)');
    expect(rows(region)[1]).toHaveTextContent('Ana: −1 life');
  });

  it("offers a player Revert on their own 10 latest only, and none on others'", async () => {
    await openWith(12);
    const region = recent();
    expect(revertButtons(region)).toHaveLength(10);
    fireEvent.click(revertButtons(region)[1]!);
    expect(submitted()).toEqual([reverts(11)]);
  });

  it("offers none on another player's events", async () => {
    await openWith(3, 'player', 3);
    expect(revertButtons(recent())).toHaveLength(0);
  });

  it("offers the host the game's 10 latest", async () => {
    await open(game({ last_seq: 0, seats: [seat(1, 'Ana'), seat(2, 'Alice')] }), 'host', 1);
    play(12);
    expect(revertButtons(recent())).toHaveLength(10);
  });

  it('strikes a reverted row through and names who reverted it', async () => {
    await openWith(2);
    const region = recent();
    remote(3, 'event_reverted', { target_seq: 2 });
    const row = rows(region)[0]!;
    expect(row.querySelector('del')).toHaveTextContent('Ana: −1 life');
    expect(row).toHaveTextContent('reverted by Alice');
    expect(panel('Ana')).toHaveAccessibleName(/39 life/);
  });

  it('adds no row until asked, so that no button moves', async () => {
    await openWith(2);
    const region = recent();
    play(1, 3);
    expect(rows(region)).toHaveLength(2);
    fireEvent.click(within(region).getByRole('button', { name: 'Show new actions (1)' }));
    expect(rows(region)).toHaveLength(3);
  });

  it('asks the server for the events before joining, and lists them', async () => {
    await open(game({ last_seq: 2 }), 'player', 2);
    expect(currentSocket().sent).toContainEqual({ type: 'sync', since: 0 });
    play(2);
    expect(rows(recent())).toHaveLength(2);
  });

  it('closes with Escape and gives the focus back', async () => {
    await openWith(1);
    const region = recent();
    fireEvent.keyDown(region, { key: 'Escape' });
    expect(screen.queryByRole('region', { name: 'Recent actions' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Recent actions' })).toHaveFocus();
  });
});
