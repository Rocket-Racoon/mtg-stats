import { initialState } from '@mtg-stats/game-core';
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useConnectionNotice } from './useConnectionNotice';

type Props = Parameters<typeof useConnectionNotice>[0];

const state = initialState('game-1');
const online: Props = { status: 'online', state, pendingCount: 0 };

const mount = (initialProps: Props = online) =>
  renderHook((props: Props) => useConnectionNotice(props), { initialProps });

describe('useConnectionNotice (S-6.3.6)', () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it('says "Reconnecting…" only after 2 s offline, across retries', () => {
    const { result, rerender } = mount();
    rerender({ ...online, status: 'offline' });
    act(() => vi.advanceTimersByTime(1000));
    rerender({ ...online, status: 'connecting' });
    act(() => vi.advanceTimersByTime(999));
    expect(result.current).toBe('');

    act(() => vi.advanceTimersByTime(1));

    expect(result.current).toBe('Reconnecting…');
    rerender(online);
    expect(result.current).toBe('');
    rerender({ ...online, status: 'offline' });
    expect(result.current).toBe('');
  });

  it('says that changes will sync while actions are pending offline', () => {
    const { result, rerender } = mount({ ...online, status: 'offline', pendingCount: 2 });
    expect(result.current).toBe('Offline — changes will sync');

    rerender({ ...online, pendingCount: 2 });
    expect(result.current).toBe('');
  });

  it.each([
    { ...online, status: 'closed' as const },
    { ...online, status: 'connecting' as const, state: null },
  ])('stays silent when $status with nothing to reconnect', (props) => {
    const { result } = mount(props);
    act(() => vi.advanceTimersByTime(5000));
    expect(result.current).toBe('');
  });
});
