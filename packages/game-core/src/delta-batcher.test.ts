// S-6.4.3: the delta batcher (T-6.4.3.1).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createDeltaBatcher } from './delta-batcher';

const setup = () => {
  const commit = vi.fn();
  const batcher = createDeltaBatcher({
    commit,
    setTimer: (callback, ms) => {
      const id = setTimeout(callback, ms);
      return () => clearTimeout(id);
    },
  });
  return { commit, batcher };
};

describe('delta batcher', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('commits one net delta 1.5 s after the last step', () => {
    const { commit, batcher } = setup();
    for (let i = 0; i < 5; i += 1) {
      batcher.add(1);
      vi.advanceTimersByTime(300);
    }
    expect(batcher.getDelta()).toBe(5);
    vi.advanceTimersByTime(1199);
    expect(commit).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(commit.mock.calls).toEqual([[5]]);
    expect(batcher.getDelta()).toBe(0);
  });

  it('commits nothing when the net delta is zero', () => {
    const { commit, batcher } = setup();
    batcher.add(1);
    batcher.add(-1);
    vi.advanceTimersByTime(5000);
    batcher.flush();
    expect(commit).not.toHaveBeenCalled();
  });

  it('discards a cancelled batch', () => {
    const { commit, batcher } = setup();
    batcher.add(3);
    batcher.cancel();
    vi.advanceTimersByTime(5000);
    expect(batcher.getDelta()).toBe(0);
    expect(commit).not.toHaveBeenCalled();
  });

  it('commits at once on flush, and only once', () => {
    const { commit, batcher } = setup();
    batcher.add(-10);
    batcher.flush();
    vi.advanceTimersByTime(5000);
    expect(commit.mock.calls).toEqual([[-10]]);
  });

  it('stays open while held and restarts the quiet period on release', () => {
    const { commit, batcher } = setup();
    batcher.add(1);
    batcher.hold();
    batcher.add(10);
    vi.advanceTimersByTime(5000);
    expect(commit).not.toHaveBeenCalled();
    batcher.release();
    vi.advanceTimersByTime(1500);
    expect(commit.mock.calls).toEqual([[11]]);
  });

  it('never exceeds the largest delta an event may carry', () => {
    const { batcher } = setup();
    batcher.add(5000);
    expect(batcher.getDelta()).toBe(999);
    batcher.add(-5000);
    expect(batcher.getDelta()).toBe(-999);
  });
});
