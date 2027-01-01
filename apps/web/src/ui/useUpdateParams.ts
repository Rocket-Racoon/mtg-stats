import { useLayoutEffect, useRef } from 'react';
import { useSearchParams } from 'react-router';

/**
 * The URL's parameters and a way to change them; an empty value removes one. Changes build on the
 * latest ones, not the last rendered: a date field commits on blur, and the click that caused the
 * blur can arrive before the next render. (`setSearchParams(fn)` has the same stale value.)
 */
export function useUpdateParams(): [URLSearchParams, (changes: Record<string, string>) => void] {
  const [params, setParams] = useSearchParams();
  const latest = useRef(params);
  useLayoutEffect(() => {
    latest.current = params;
  }, [params]);
  const update = (changes: Record<string, string>) => {
    const next = new URLSearchParams(latest.current);
    for (const [name, value] of Object.entries(changes)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    latest.current = next;
    setParams(next, { replace: true });
  };
  return [params, update];
}
