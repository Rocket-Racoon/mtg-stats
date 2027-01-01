// S-6.4.4: commander damage, damage and drain, through the real route table with a fake socket.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useLastAmounts } from '../games/table/damage';
import {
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

const atraxa = { card_id: null, name: 'Atraxa' };
const table = () =>
  game({
    seats: [seat(1, 'Ana', { commanders: [atraxa] }), seat(2, 'Alice'), seat(3, 'Bo')],
  });

const chip = () => screen.getByRole('button', { name: 'Drag commander damage from Atraxa' });
const lifeBadge = () => screen.getByRole('button', { name: /Drag Ana's life total/ });
const cell = (name: string) => panel(name).closest('li')!;
const dialog = () => screen.getByRole('dialog', { name: 'Deal damage from Ana' });
const radio = (name: string) => within(dialog()).getByRole('radio', { name: new RegExp(name) });
const amount = () => within(dialog()).getByRole('spinbutton', { name: 'Amount' });
const confirm = () => fireEvent.click(within(dialog()).getByRole('button', { name: 'Confirm' }));
const openMenuFlow = () => {
  fireEvent.click(within(panel('Ana')).getByRole('button', { name: 'Seat menu' }));
  fireEvent.click(screen.getByRole('button', { name: 'Deal damage…' }));
};
// Longer than the 50 ms for which dnd-kit swallows the click that ends a pointer drag.
const tick = () => act(() => vi.advanceTimersByTimeAsync(60));

/** jsdom has no layout: seat cells sit side by side, and what is in one is at its corner. */
const rectOf = (element: Element) => {
  const li = element.closest('.table-seats > li');
  const column = li ? Array.from(li.parentElement!.children).indexOf(li) : -1;
  const isCell = element === li;
  const size = isCell ? 200 : 50;
  return DOMRect.fromRect({ x: Math.max(column, 0) * 300, y: 0, width: size, height: size });
};

const key = (target: Element | Document, code: string) => fireEvent.keyDown(target, { code });

beforeEach(() => {
  setUpTable();
  useLastAmounts.setState({ amounts: {} });
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    return rectOf(this);
  });
});

afterEach(() => {
  tearDownTable();
  vi.restoreAllMocks();
});

describe('dragging', () => {
  const pointerDrag = async (from: Element, x: number) => {
    fireEvent.pointerDown(from, { isPrimary: true, button: 0, clientX: 10, clientY: 10 });
    fireEvent.pointerMove(document, { clientX: 30, clientY: 10 });
    await tick();
    fireEvent.pointerMove(document, { clientX: x, clientY: 100 });
    await tick();
  };
  const drop = async () => {
    fireEvent.pointerUp(document);
    await tick();
  };

  it('opens on "Commander damage" with amount 1 when the chip is dropped on a seat', async () => {
    await open(table());
    await pointerDrag(chip(), 700);
    expect(cell('Bo')).toHaveAttribute('data-drop', 'over');
    expect(cell('Alice')).toHaveAttribute('data-drop', 'valid');
    expect(cell('Ana')).not.toHaveAttribute('data-drop');
    await drop();
    expect(radio('Commander damage')).toBeChecked();
    expect(amount()).toHaveValue(1);
    fireEvent.click(within(dialog()).getByRole('button', { name: 'Increase amount' }));
    confirm();
    expect(submitted()).toEqual([
      {
        type: 'commander_damage',
        payload: { source_seat: 1, commander: 0, target_seat: 3, amount: 2 },
      },
    ]);
    expect(panel('Bo')).toHaveAccessibleName(/38 life/);
    expect(within(panel('Bo')).getByText(/Ana \(Atraxa\): 2/)).toBeInTheDocument();
  });

  it('offers "Damage" and "Drain" from the life total', async () => {
    await open(table());
    await pointerDrag(lifeBadge(), 700);
    await drop();
    expect(
      within(dialog()).queryByRole('radio', { name: 'Commander damage' }),
    ).not.toBeInTheDocument();
    expect(radio('Damage')).toBeChecked();
    expect(radio('Drain')).toBeEnabled();
    confirm();
    expect(submitted()).toEqual([
      { type: 'life_changed', payload: { seat: 3, delta: -1, source_seat: 1 } },
    ]);
  });

  it('sends a drain from my seat to the target', async () => {
    await open(table());
    await pointerDrag(lifeBadge(), 700);
    await drop();
    fireEvent.click(radio('Drain'));
    confirm();
    expect(submitted()).toEqual([
      { type: 'drain', payload: { source_seat: 1, target_seat: 3, amount: 1 } },
    ]);
  });

  it('does not highlight or drop on an eliminated seat', async () => {
    const state = table();
    state.seats[2] = seat(3, 'Bo', out);
    await open(state);
    await pointerDrag(chip(), 700);
    expect(cell('Bo')).not.toHaveAttribute('data-drop');
    await drop();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('is cancelled by Escape', async () => {
    await open(table());
    await pointerDrag(chip(), 700);
    key(document, 'Escape');
    await tick();
    expect(cell('Bo')).not.toHaveAttribute('data-drop');
    await drop();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
  });

  it('works with the keyboard: space, arrows to a seat, space', async () => {
    await open(table());
    chip().focus();
    key(chip(), 'Space');
    await tick();
    key(document, 'ArrowRight');
    await tick();
    expect(cell('Alice')).toHaveAttribute('data-drop', 'over');
    key(document, 'ArrowRight');
    await tick();
    expect(cell('Bo')).toHaveAttribute('data-drop', 'over');
    key(document, 'Space');
    await tick();
    expect(within(dialog()).getByRole('combobox', { name: 'Target' })).toHaveValue('3');
  });

  it('is offered from the own seat only', async () => {
    await open(table(), 'player', 2);
    expect(
      screen.queryByRole('button', { name: 'Drag commander damage from Atraxa' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Drag Alice's life total/ })).toBeInTheDocument();
  });
});

describe('"Deal damage…" from the seat menu', () => {
  it('records the same event from target, type, amount and Enter', async () => {
    await open(table());
    openMenuFlow();
    fireEvent.change(within(dialog()).getByRole('combobox', { name: 'Target' }), {
      target: { value: '3' },
    });
    fireEvent.click(radio('Commander damage'));
    fireEvent.change(amount(), { target: { value: '5' } });
    fireEvent.keyDown(amount(), { key: 'Enter' });
    expect(submitted()).toEqual([
      {
        type: 'commander_damage',
        payload: { source_seat: 1, commander: 0, target_seat: 3, amount: 5 },
      },
    ]);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('starts from the last amount used for the same source', async () => {
    await open(table());
    openMenuFlow();
    fireEvent.change(amount(), { target: { value: '7' } });
    confirm();
    openMenuFlow();
    expect(amount()).toHaveValue(7);
    fireEvent.click(radio('^Damage'));
    expect(amount()).toHaveValue(1);
  });

  it('sends nothing for an amount outside 1 to 999', async () => {
    await open(table());
    openMenuFlow();
    fireEvent.change(amount(), { target: { value: '0' } });
    fireEvent.keyDown(amount(), { key: 'Enter' });
    confirm();
    expect(submitted()).toEqual([]);
    expect(dialog()).toBeInTheDocument();
  });

  it('closes, sending nothing, when the picked target is eliminated', async () => {
    await open(table());
    openMenuFlow();
    fireEvent.change(within(dialog()).getByRole('combobox', { name: 'Target' }), {
      target: { value: '3' },
    });
    remote(2, 'player_conceded', { seat: 3 });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(submitted()).toEqual([]);
  });

  it('follows the seats left while no target was picked', async () => {
    await open(table());
    openMenuFlow();
    remote(2, 'player_conceded', { seat: 2 });
    expect(within(dialog()).getByRole('combobox', { name: 'Target' })).toHaveValue('3');
  });

  it('closes when the chosen target is eliminated meanwhile', async () => {
    await open(table());
    openMenuFlow();
    remote(2, 'player_conceded', { seat: 2 });
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(within(dialog()).queryByRole('option', { name: 'Alice' })).not.toBeInTheDocument();
    remote(3, 'player_conceded', { seat: 1 });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
