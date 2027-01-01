import { useEffect, useRef } from 'react';
import { useSearchParams } from 'react-router';

/**
 * Drops URL filters that belong to one playgroup when the active one changes. `names` must be a
 * constant: a new array on every render would re-run the effect.
 */
export function useClearParamsOnSwitch(
  playgroupId: string | undefined,
  names: readonly string[],
): void {
  const [, setParams] = useSearchParams();
  const previous = useRef(playgroupId);
  useEffect(() => {
    const before = previous.current;
    if (playgroupId === undefined) return;
    previous.current = playgroupId;
    if (before === undefined || before === playgroupId) return;
    setParams(
      (current) => {
        for (const name of names) current.delete(name);
        return current;
      },
      { replace: true },
    );
  }, [playgroupId, names, setParams]);
}
