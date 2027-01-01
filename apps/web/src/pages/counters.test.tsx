// S-6.4.5: counters, commander tax, monarch and initiative, through the real route table.
import type { Seat } from '@mtg-stats/game-core';
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useCounterView } from '../games/table/CountersPanel';
import {
  game,
  open,
  panel,
  remote,
  seat,
  setUpTable,
  submitted,
  tearDownTable,
} from '../test/live-table';

const ana = (extra: Partial<Seat> = {}) =>
  game({ seats: [seat(1, 'Ana', extra), seat(2, 'Alice'), seat(3, 'Bo')] });

const inPanel = (name: string) => within(panel(name));
const openCounters = (name = 'Ana') =>
  fireEvent.click(inPanel(name).getByRole('button', { name: 'Counters' }));
const button = (label: string) => screen.getByRole('button', { name: label });
const click = (label: string) => fireEvent.click(button(label), { detail: 0 });
const wait = (ms = 1500) => act(() => vi.advanceTimersByTime(ms));
const showAll = () =>
  fireEvent.click(inPanel('Ana').getByRole('checkbox', { name: 'Show all counters' }));

beforeEach(() => {
  setUpTable();
  useCounterView.setState({ showAll: false });
});
afterEach(tearDownTable);

describe('counters', () => {
  it('hides counters at 0 until "Show all counters" is on', async () => {
    await open(ana({ energy: 2 }));
    openCounters();
    expect(button('Add 1 energy to Ana')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add 1 poison to Ana' })).not.toBeInTheDocument();
    showAll();
    expect(button('Add 1 poison to Ana')).toBeInTheDocument();
    expect(button('Add 1 experience to Ana')).toBeInTheDocument();
  });

  const controls = () =>
    within(inPanel('Ana').getByRole('group', { name: 'Counter controls' }))
      .getAllByRole('button', { name: /^Add/ })
      .map((b) => b.getAttribute('aria-label'));

  it('keeps its rows while open, and only adds new ones below', async () => {
    await open(ana({ poison: 1, experience: 1 }));
    openCounters();
    const rows = ['Add 1 poison to Ana', 'Add 1 experience to Ana'];
    expect(controls()).toEqual(rows);
    click('Remove 1 poison from Ana');
    wait();
    expect(controls()).toEqual(rows);
    remote(2, 'counter_changed', { seat: 1, counter: 'energy', delta: 1 });
    expect(controls()).toEqual([...rows, 'Add 1 energy to Ana']);
    openCounters();
    openCounters();
    expect(controls()).toEqual(['Add 1 energy to Ana', 'Add 1 experience to Ana']);
  });

  it('drops the rows at 0 when "Show all counters" is turned off', async () => {
    await open(ana({ energy: 1 }));
    openCounters();
    showAll();
    expect(controls()).toHaveLength(3);
    showAll();
    expect(controls()).toEqual(['Add 1 energy to Ana']);
  });

  it('has the counter summary below the controls, so that it cannot push them', async () => {
    await open(ana({ poison: 1 }));
    openCounters();
    const group = inPanel('Ana').getByRole('group', { name: 'Counter controls' });
    const summary = inPanel('Ana').getByRole('list', { name: 'Counters' });
    expect(group.compareDocumentPosition(summary)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it('batches taps into one change per counter', async () => {
    await open(ana());
    openCounters();
    showAll();
    click('Add 1 poison to Ana');
    click('Add 1 poison to Ana');
    click('Add 1 energy to Ana');
    click('Add 1 experience to Ana');
    expect(submitted()).toEqual([]);
    wait();
    expect(submitted()).toEqual([
      { type: 'poison_changed', payload: { seat: 1, delta: 2 } },
      { type: 'counter_changed', payload: { seat: 1, counter: 'energy', delta: 1 } },
      { type: 'counter_changed', payload: { seat: 1, counter: 'experience', delta: 1 } },
    ]);
  });

  it('never takes a counter below 0', async () => {
    await open(ana({ energy: 1 }));
    openCounters();
    click('Remove 1 energy from Ana');
    click('Remove 1 energy from Ana');
    wait();
    expect(submitted()).toEqual([
      { type: 'counter_changed', payload: { seat: 1, counter: 'energy', delta: -1 } },
    ]);
  });

  it('sends what is pending when the panel is closed', async () => {
    await open(ana({ poison: 1 }));
    openCounters();
    click('Add 1 poison to Ana');
    openCounters();
    expect(submitted()).toEqual([{ type: 'poison_changed', payload: { seat: 1, delta: 1 } }]);
  });

  it('shows the thresholds of the game for poison and commander damage', async () => {
    const state = ana({ poison: 7 });
    state.settings = { ...state.settings, poison_threshold: 12 };
    state.commander_damage = { '1': { '2:0': 14 } };
    await open(state);
    expect(inPanel('Ana').getByText('Poison 7 / 12')).toBeInTheDocument();
    expect(inPanel('Ana').getByText(/Alice \(Commander\): 14 \/ 21/)).toBeInTheDocument();
  });

  it('shows a seat as eliminated by poison once it reaches the threshold', async () => {
    await open(ana({ poison: 9 }));
    remote(2, 'poison_changed', { seat: 1, delta: 1 });
    expect(inPanel('Ana').getByText('Eliminated: poison')).toBeInTheDocument();
    expect(inPanel('Ana').getByText('Poison 10 / 10')).toBeInTheDocument();
  });
});

describe('commander tax', () => {
  it('counts each commander\'s casts, and "−" undoes down to 0', async () => {
    await open(
      ana({
        commanders: [
          { card_id: null, name: 'Tymna' },
          { card_id: null, name: 'Kraum' },
        ],
        commander_cast: [0, 0],
      }),
    );
    expect(button('Undo a cast of Tymna')).toHaveAttribute('aria-disabled', 'true');
    click('Undo a cast of Tymna');
    click('Cast Tymna');
    expect(inPanel('Ana').getByText('Tax +2')).toBeInTheDocument();
    click('Cast Tymna');
    expect(inPanel('Ana').getByText('Tax +4')).toBeInTheDocument();
    click('Undo a cast of Tymna');
    expect(submitted().map((e) => e.payload)).toEqual([
      { seat: 1, commander: 0, delta: 1 },
      { seat: 1, commander: 0, delta: 1 },
      { seat: 1, commander: 0, delta: -1 },
    ]);
  });
});

describe('monarch and initiative', () => {
  const choose = (name: string, action: string) => {
    fireEvent.click(inPanel(name).getByRole('button', { name: 'Seat menu' }));
    click(action);
  };

  it.each([
    ['Make monarch', 'monarch_set', 'Monarch'],
    ['Take the initiative', 'initiative_set', 'Initiative'],
  ])('records "%s" from a seat menu and shows one token', async (action, type, label) => {
    await open(ana());
    choose('Alice', action);
    expect(submitted()).toEqual([{ type, payload: { seat: 2 } }]);
    expect(screen.getAllByRole('img', { name: label })).toHaveLength(1);
    expect(inPanel('Alice').getByRole('img', { name: label })).toBeInTheDocument();
    const toggle = inPanel('Alice').getByRole('button', { name: 'Seat menu' });
    expect(toggle).toHaveFocus();
    fireEvent.click(toggle);
    expect(button(action)).toHaveAttribute('aria-disabled', 'true');
    click(action);
    expect(submitted()).toHaveLength(1);
    fireEvent.click(toggle);
    choose('Bo', action);
    expect(screen.getAllByRole('img', { name: label })).toHaveLength(1);
    expect(inPanel('Bo').getByRole('img', { name: label })).toBeInTheDocument();
  });

  it('keeps the room for the tokens wherever they are', async () => {
    await open(ana());
    const room = () => [
      document.querySelectorAll('.token-tray').length,
      document.querySelectorAll('.token-slot').length,
      screen.getAllByRole('button', { name: 'Seat menu' }).length,
    ];
    expect(room()).toEqual([1, 3, 3]);
    remote(2, 'monarch_set', { seat: 2 });
    remote(3, 'initiative_set', { seat: 2 });
    expect(room()).toEqual([1, 3, 3]);
  });

  it('drags the crown to a seat with the keyboard', async () => {
    const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: Element,
    ) {
      const li = this.closest('.table-seats > li');
      // The tray is beside the seats, over none of them.
      const x = li ? Array.from(li.parentElement!.children).indexOf(li) * 300 : -300;
      const size = this === li ? 200 : 50;
      return DOMRect.fromRect({ x, y: 0, width: size, height: size });
    });
    await open(ana());
    const crown = button('Drag the monarch');
    const key = (target: Element | Document, code: string) =>
      act(async () => {
        fireEvent.keyDown(target, { code });
        await vi.advanceTimersByTimeAsync(60);
      });
    await key(crown, 'Space');
    await key(document, 'ArrowRight');
    await key(document, 'ArrowRight');
    await key(document, 'Space');
    expect(submitted()).toEqual([{ type: 'monarch_set', payload: { seat: 2 } }]);
    rect.mockRestore();
  });

  it('is limited to the own seat in a strict game, and absent for spectators', async () => {
    const state = ana();
    state.settings = { ...state.settings, trust_mode: 'strict' };
    await open(state, 'player', 1);
    expect(inPanel('Alice').queryByRole('button', { name: 'Seat menu' })).not.toBeInTheDocument();
    expect(inPanel('Alice').queryByRole('button', { name: 'Counters' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cast Commander' })).toBeInTheDocument();
  });

  it('shows a held token without controls to a spectator', async () => {
    await open(game({ monarch: 2 }), 'spectator', null);
    expect(inPanel('Alice').getByRole('img', { name: 'Monarch' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Drag the/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Cast/ })).not.toBeInTheDocument();
  });
});
