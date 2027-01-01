// S-6.5.2: life controls. Haptics (AC3) are not built: expo-haptics is not installed.
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { Dimensions } from 'react-native';
import { GestureHandlerRootView, State } from 'react-native-gesture-handler';
import {
  createGestureController,
  fireGestureHandler,
  getByGestureTestId,
} from 'react-native-gesture-handler/jest-utils';
import { PersonalTable } from '../games/PersonalTable';
import { started } from './fake-socket';

const size = (width: number, height: number) => {
  const metrics = { width, height, scale: 3, fontScale: 1 };
  Dimensions.set({ window: metrics, screen: metrics });
};

beforeEach(() => {
  jest.useFakeTimers();
  size(390, 844);
});
afterEach(() => jest.useRealTimers());

async function table(canChange = true) {
  const onLifeChange = jest.fn();
  await render(
    <GestureHandlerRootView>
      <PersonalTable
        state={started(['Ada', 'Bob'])}
        mySeat={1}
        canChange={canChange}
        onLifeChange={onLifeChange}
      />
    </GestureHandlerRootView>,
  );
  return onLifeChange;
}

const advance = (ms: number) =>
  act(async () => {
    jest.advanceTimersByTime(ms);
  });

const tap = (half: 'up' | 'down') =>
  act(async () => {
    fireGestureHandler(getByGestureTestId(`life-tap-${half}`), [
      { state: State.BEGAN },
      { state: State.ACTIVE },
      { state: State.END },
    ]);
  });

const action = (name: string) =>
  fireEvent(screen.getByTestId('life-control'), 'accessibilityAction', {
    nativeEvent: { actionName: name },
  });

it('batches taps and commits once, 1.5 s after the last one', async () => {
  const commit = await table();
  await tap('up');
  await tap('up');
  await tap('up');
  await tap('down');
  expect(screen.getByText('+2')).toBeTruthy();
  await advance(1499);
  expect(commit).not.toHaveBeenCalled();
  await advance(1);
  expect(commit.mock.calls).toEqual([[1, 2]]);
  expect(screen.queryByText('+2')).toBeNull();
});

it.each([
  ['up', 1, '+'],
  ['down', -1, '−'],
] as const)('holding the %s half applies 10, then 10 every 600 ms', async (half, sign, mark) => {
  const commit = await table();
  const hold = createGestureController(`life-hold-${half}`);
  await act(async () => {
    hold.begin();
    hold.activate();
  });
  expect(screen.getByText(`${mark}10`)).toBeTruthy();
  await advance(600);
  expect(screen.getByText(`${mark}20`)).toBeTruthy();
  await advance(600);
  await advance(500);
  expect(commit).not.toHaveBeenCalled();
  await act(async () => {
    hold.end();
  });
  await advance(1500);
  expect(commit.mock.calls).toEqual([[1, sign * 30]]);
});

it('offers increment and decrement to a screen reader, 1 life each', async () => {
  const commit = await table();
  await action('decrement');
  await action('decrement');
  await action('increment');
  await advance(1500);
  expect(commit.mock.calls).toEqual([[1, -1]]);
});

it('keeps the pending batch when the phone is rotated', async () => {
  const commit = await table();
  await tap('up');
  await act(async () => size(844, 390));
  expect(screen.getByText('+1')).toBeTruthy();
  await advance(1500);
  expect(commit.mock.calls).toEqual([[1, 1]]);
});

it('changes nothing when my life cannot be changed', async () => {
  const commit = await table(false);
  await action('increment');
  await advance(2000);
  expect(commit).not.toHaveBeenCalled();
});
