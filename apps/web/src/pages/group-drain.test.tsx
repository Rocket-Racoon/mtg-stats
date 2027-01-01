// S-6.4.7: group drain, through the real route table with a fake socket.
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

const four = () =>
  game({
    seats: [seat(1, 'Ana'), seat(2, 'Bob'), seat(3, 'Cara'), seat(4, 'Dan')],
    order: [1, 2, 3, 4],
  });

const lifeBadge = () => screen.getByRole('button', { name: /Drag Ana's life total/ });
const zone = () => screen.getByText('Each opponent');
const dialog = () => screen.getByRole('dialog', { name: 'Each opponent of Ana loses life' });
const amount = () => within(dialog()).getByRole('spinbutton', { name: 'Amount' });
const gain = () => within(dialog()).getByRole('checkbox', { name: 'Gain the total' });
const preview = () => within(dialog()).getByRole('status');
const confirm = () => fireEvent.click(within(dialog()).getByRole('button', { name: 'Confirm' }));
const openMenuFlow = () => {
  fireEvent.click(within(panel('Ana')).getByRole('button', { name: 'Seat menu' }));
  fireEvent.click(screen.getByRole('button', { name: 'Each opponent loses…' }));
};
const tick = () => act(() => vi.advanceTimersByTimeAsync(60));
const key = (target: Element | Document, code: string) => fireEvent.keyDown(target, { code });

const drained = (n: number, gained: boolean) => [
  { type: 'group_drain', payload: { source_seat: 1, amount: n, gain: gained } },
];

/** jsdom has no layout: seat cells sit side by side, and the zone is far below them. */
const rectOf = (element: Element) => {
  if (element.classList.contains('group-drop')) {
    return DOMRect.fromRect({ x: 0, y: 600, width: 200, height: 50 });
  }
  const li = element.closest('.table-seats > li');
  const column = li ? Array.from(li.parentElement!.children).indexOf(li) : -1;
  const size = element === li ? 200 : 50;
  return DOMRect.fromRect({ x: Math.max(column, 0) * 300, y: 0, width: size, height: size });
};

beforeEach(() => {
  setUpTable();
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    return rectOf(this);
  });
});

afterEach(() => {
  tearDownTable();
  vi.restoreAllMocks();
});

const dragToZone = async (from: Element) => {
  fireEvent.pointerDown(from, { isPrimary: true, button: 0, clientX: 10, clientY: 10 });
  fireEvent.pointerMove(document, { clientX: 30, clientY: 10 });
  await tick();
  fireEvent.pointerMove(document, { clientX: 100, clientY: 620 });
  await tick();
};
const drop = async () => {
  fireEvent.pointerUp(document);
  await tick();
};

describe('the "Each opponent" zone', () => {
  it('opens the popover, gain off, and records one group_drain', async () => {
    await open(four());
    await dragToZone(lifeBadge());
    expect(zone()).toHaveAttribute('data-drop', 'over');
    await drop();
    expect(gain()).not.toBeChecked();
    fireEvent.change(amount(), { target: { value: '3' } });
    expect(preview()).toHaveTextContent('Bob, Cara, Dan −3');
    expect(within(preview()).getByText('· You +9')).not.toBeVisible();
    fireEvent.click(gain());
    expect(preview()).toHaveTextContent('Bob, Cara, Dan −3 · You +9');
    expect(within(preview()).getByText('· You +9')).toBeVisible();
    confirm();
    expect(submitted()).toEqual(drained(3, true));
    expect(panel('Ana')).toHaveAccessibleName(/49 life/);
    for (const name of ['Bob', 'Cara', 'Dan']) {
      expect(panel(name)).toHaveAccessibleName(/37 life/);
    }
  });

  it('is reached with the keyboard sensor', async () => {
    await open(four());
    lifeBadge().focus();
    key(lifeBadge(), 'Space');
    await tick();
    key(document, 'ArrowLeft');
    await tick();
    expect(zone()).toHaveAttribute('data-drop', 'over');
    key(document, 'Space');
    await tick();
    expect(dialog()).toBeInTheDocument();
  });

  it('records nothing when the popover is cancelled', async () => {
    await open(four());
    openMenuFlow();
    fireEvent.click(within(dialog()).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
  });

  it('is not offered to a spectator', async () => {
    await open(four(), 'spectator', null);
    expect(screen.queryByText('Each opponent')).not.toBeInTheDocument();
  });

  it('does not take a commander chip', async () => {
    await open(four());
    const chip = within(panel('Ana')).getByRole('button', { name: /Drag commander damage/ });
    await dragToZone(chip);
    expect(zone()).not.toHaveAttribute('data-drop');
    await drop();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('the seat menu', () => {
  it.each([false, true])('records the same event by Enter (gain %s)', async (gained) => {
    await open(four());
    openMenuFlow();
    expect(amount()).toHaveFocus();
    fireEvent.change(amount(), { target: { value: '3' } });
    if (gained) fireEvent.click(gain());
    fireEvent.keyDown(amount(), { key: 'Enter' });
    expect(submitted()).toEqual(drained(3, gained));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('eliminated opponents', () => {
  it('are left out of the preview and the total', async () => {
    const state = four();
    state.seats[2] = seat(3, 'Cara', out);
    await open(state);
    openMenuFlow();
    fireEvent.change(amount(), { target: { value: '3' } });
    fireEvent.click(gain());
    expect(preview()).toHaveTextContent('Bob, Dan −3 · You +6');
    expect(preview()).not.toHaveTextContent('Cara');
  });

  it('drop out of an open popover when eliminated meanwhile', async () => {
    await open(four());
    openMenuFlow();
    fireEvent.click(gain());
    remote(2, 'player_conceded', { seat: 3 });
    expect(preview()).toHaveTextContent('Bob, Dan −1 · You +2');
  });
});

describe('undo', () => {
  const ctrlZ = () => fireEvent.keyDown(document.body, { key: 'z', ctrlKey: true });

  it('is not triggered by Ctrl+Z while the popover is open', async () => {
    await open(game({ last_seq: 0 }), 'player', 2);
    remote(1, 'life_changed', { seat: 1, delta: -1 });
    fireEvent.click(within(panel('Alice')).getByRole('button', { name: 'Seat menu' }));
    fireEvent.click(screen.getByRole('button', { name: 'Each opponent loses…' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    ctrlZ();
    expect(submitted()).toEqual([]);
  });

  it('takes back a whole group drain, gain included, with one revert', async () => {
    await open({ ...four(), last_seq: 0 });
    openMenuFlow();
    fireEvent.change(amount(), { target: { value: '3' } });
    fireEvent.click(gain());
    confirm();
    const sent = currentSocket().sent.find((m) => m.type === 'submit')!;
    const { event_id } = (sent as { event: { event_id: string } }).event;
    act(() =>
      currentSocket().receive({
        type: 'event',
        event: {
          v: 1,
          event_id,
          game_id: 'game-1',
          seq: 1,
          type: 'group_drain',
          payload: { source_seat: 1, amount: 3, gain: true },
          actor: { kind: 'player', player_id: 'p1' },
          on_behalf_of_seat: null,
          ts: '2027-01-01T12:00:00.000Z',
        },
      }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(submitted()).toEqual([
      ...drained(3, true),
      { type: 'event_reverted', payload: { target_seq: 1 } },
    ]);
    for (const name of ['Ana', 'Bob', 'Cara', 'Dan']) {
      expect(panel(name)).toHaveAccessibleName(/40 life/);
    }
  });
});

describe('without an opponent left', () => {
  it('keeps the menu action, disabled', async () => {
    const state = four();
    state.phase = 'ending';
    for (const i of [1, 2, 3]) state.seats[i] = seat(i + 1, `Out${i}`, out);
    await open(state);
    fireEvent.click(screen.getByRole('button', { name: 'Show the table' }));
    fireEvent.click(within(panel('Ana')).getByRole('button', { name: 'Seat menu' }));
    const item = screen.getByRole('button', { name: 'Each opponent loses…' });
    expect(item).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(item);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
