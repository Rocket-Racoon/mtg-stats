import { Draggable } from './Draggable';
import type { Token } from './drag';

const CROWN = 'M3 7l5 4 4-6 4 6 5-4-2 12H5z';
const DUNGEON = 'M4 21V10a8 8 0 0 1 16 0v11M9 21v-7h6v7';

export const TOKENS: readonly { token: Token; name: string; action: string; path: string }[] = [
  { token: 'monarch', name: 'Monarch', action: 'Make monarch', path: CROWN },
  { token: 'initiative', name: 'Initiative', action: 'Take the initiative', path: DUNGEON },
];

export function Icon({ path, label }: { path: string; label?: string }) {
  return (
    <svg
      className="seat-icon"
      viewBox="0 0 24 24"
      {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}
    >
      <path d={path} />
    </svg>
  );
}

/**
 * The monarch crown or the initiative token (S-6.4.5): on its holder's seat, or beside the table
 * while nobody holds it, so there is only ever one of each.
 */
export function TokenView({
  token,
  holder,
  movable,
}: {
  token: Token;
  holder: number | null;
  movable: boolean;
}) {
  const { name, path } = TOKENS.find((t) => t.token === token)!;
  if (!movable) return <Icon path={path} label={name} />;
  return (
    <Draggable
      id={`token-${token}`}
      data={{ type: 'token', token, holder }}
      label={`Drag the ${token}`}
      className="token"
    >
      <Icon path={path} label={name} />
      {holder === null && name}
    </Draggable>
  );
}
