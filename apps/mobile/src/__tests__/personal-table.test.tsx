// S-6.5.1: the personal table view. Jest has no layout engine, so the layout tests check the flex
// arrangement and that every opponent is rendered outside any scroll view.
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactElement } from 'react';
import { Dimensions, StyleSheet } from 'react-native';
import { GestureHandlerRootView } from 'react-native-gesture-handler';
import { PersonalTable } from '../games/PersonalTable';
import { after, started } from './fake-socket';

const NAMES = ['Ada', 'Bob', 'Cy', 'Dee', 'Eve', 'Fay', 'Gus', 'Hal'];

const size = (width: number, height: number) => {
  const metrics = { width, height, scale: 3, fontScale: 1 };
  Dimensions.set({ window: metrics, screen: metrics });
};

beforeEach(() => size(390, 844));

const styleOf = (testID: string) => StyleSheet.flatten(screen.getByTestId(testID).props.style);

const show = (ui: ReactElement) => render(<GestureHandlerRootView>{ui}</GestureHandlerRootView>);

describe.each([2, 4, 8])('%i seats', (count) => {
  it('shows my seat as half the table and every opponent, in both orientations', async () => {
    await show(<PersonalTable state={started(NAMES.slice(0, count))} mySeat={1} />);
    for (const [width, height, direction] of [
      [390, 844, 'column'],
      [844, 390, 'row'],
    ] as const) {
      await act(async () => size(width, height));
      expect(styleOf('personal-table').flexDirection).toBe(direction);
      expect(styleOf('my-seat').flex).toBe(styleOf('opponents').flex);
      expect(screen.getAllByTestId(/^tile-/)).toHaveLength(count - 1);
      for (const name of NAMES.slice(1, count)) {
        expect(screen.getByLabelText(`${name}, 40 life`)).toBeTruthy();
      }
    }
  });
});

const damaged = () =>
  after(
    started(['Ada', 'Bob', 'Cy']),
    {
      type: 'commander_damage',
      payload: { source_seat: 1, commander: 0, target_seat: 2, amount: 9 },
    },
    {
      type: 'commander_damage',
      payload: { source_seat: 3, commander: 0, target_seat: 2, amount: 2 },
    },
    { type: 'poison_changed', payload: { seat: 2, delta: 3 } },
  );

it('labels a tile with name, life and the commander damage taken from me', async () => {
  await show(<PersonalTable state={damaged()} mySeat={1} />);
  expect(screen.getByLabelText('Bob, 29 life, 9 commander damage from Commander')).toBeTruthy();
  expect(screen.getByText('9 from you')).toBeTruthy();
});

it('opens a sheet with all counters and the damage from every source', async () => {
  await show(<PersonalTable state={damaged()} mySeat={1} />);
  await fireEvent.press(screen.getByTestId('tile-2'));
  expect(screen.getByText('Poison: 3')).toBeTruthy();
  expect(screen.getByText('Energy: 0')).toBeTruthy();
  expect(screen.getByText('Experience: 0')).toBeTruthy();
  expect(screen.getByText('Ada (Commander): 9')).toBeTruthy();
  expect(screen.getByText('Cy (Commander): 2')).toBeTruthy();
  await fireEvent.press(screen.getByRole('button', { name: 'Close' }));
  expect(screen.queryByTestId('seat-sheet')).toBeNull();
});
