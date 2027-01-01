import type { EliminationReason, GameState, Seat } from '@mtg-stats/game-core';
import type { KeyboardEvent } from 'react';
import type { DamageRequest } from './DamageDialog';
import { Draggable } from './Draggable';
import { LifeControls, useLifeBatch } from './LifeControls';
import { SeatMenu, type SeatMenuItem } from './SeatMenu';
import {
  REASON_LABEL,
  commanderName,
  damageReceived,
  isActiveSeat,
  seatLabel,
  seatName,
} from './seat-info';

/** 24 x 24 line icons. Decorative: the meaning is always in text beside them or in a label. */
const REASON_ICON: Record<EliminationReason, string> = {
  life: 'M12 20 4 12a5 5 0 0 1 8-6 5 5 0 0 1 8 6zM4 4l16 16',
  commander_damage: 'M4 20 18 6V3h3v3h-3M6 14l4 4',
  poison: 'M12 3c4 6 6 9 6 12a6 6 0 0 1-12 0c0-3 2-6 6-12z',
  concession: 'M5 21V3h13l-3 4 3 4H5',
  declared: 'M6 6l12 12M18 6 6 18',
};
const CROWN = 'M3 7l5 4 4-6 4 6 5-4-2 12H5z';
const DUNGEON = 'M4 21V10a8 8 0 0 1 16 0v11M9 21v-7h6v7';

function Icon({ path, label }: { path: string; label?: string }) {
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

export function SeatPanel({
  state,
  seat,
  isMine,
  canChange,
  onLifeChange,
  onConcede,
  onDeal,
}: {
  state: GameState;
  seat: Seat;
  isMine: boolean;
  canChange: boolean;
  onLifeChange: (seat: number, delta: number) => void;
  /** Given only when this seat may be conceded from this device. */
  onConcede?: (seat: number, opener: HTMLElement | null) => void;
  /** Given only when this device may deal damage from this seat. */
  onDeal?: (request: DamageRequest, opener: HTMLElement | null) => void;
}) {
  const active = isActiveSeat(state, seat);
  const reason = seat.elimination_reason;
  const damage = damageReceived(state, seat.seat);
  const batch = useLifeBatch(canChange, (delta) => onLifeChange(seat.seat, delta));

  const menu: SeatMenuItem[] = [];
  if (onDeal) {
    menu.push({
      label: 'Deal damage…',
      onSelect: (opener) =>
        onDeal(
          {
            source: seat.seat,
            commander: 0,
            target: null,
            kinds: ['commander', 'damage', 'drain'],
          },
          opener,
        ),
    });
  }
  if (onConcede) {
    menu.push({ label: 'Concede', onSelect: (opener) => onConcede(seat.seat, opener) });
  }

  /** "+" and "−" (Shift for 10) add to the batch; Enter on the seat itself commits it. */
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!canChange || event.ctrlKey || event.metaKey || event.altKey) return;
    // On some layouts (German, Spanish) Shift and the "+" key report "*".
    const shiftedPlus =
      event.shiftKey &&
      event.key === '*' &&
      event.code !== 'Digit8' &&
      event.code !== 'NumpadMultiply';
    const up = event.key === '+' || event.key === '=' || event.code === 'NumpadAdd' || shiftedPlus;
    const down = event.key === '-' || event.key === '_' || event.code === 'NumpadSubtract';
    if (up || down) {
      event.preventDefault();
      batch.add((up ? 1 : -1) * (event.shiftKey ? 10 : 1));
    } else if (event.key === 'Enter' && event.target === event.currentTarget) {
      event.preventDefault();
      batch.flush();
    }
  };
  return (
    <div
      role="group"
      aria-label={seatLabel(state, seat, isMine)}
      className="seat-panel"
      data-active={active}
      data-eliminated={reason !== null}
      tabIndex={canChange ? 0 : undefined}
      aria-keyshortcuts={canChange ? '+ - Enter Escape' : undefined}
      onKeyDown={onKeyDown}
    >
      <div className="seat-head">
        <span className="seat-name">{seatName(seat)}</span>
        {isMine && <span className="seat-badge">You</span>}
        {active && <span className="seat-badge">Turn</span>}
        {state.monarch === seat.seat && <Icon path={CROWN} label="Monarch" />}
        {state.initiative === seat.seat && <Icon path={DUNGEON} label="Initiative" />}
        {menu.length > 0 && <SeatMenu items={menu} />}
      </div>
      <LifeControls name={seatName(seat)} allowed={canChange} batch={batch}>
        {onDeal ? (
          <Draggable
            id={`life-${seat.seat}`}
            data={{ type: 'life', seat: seat.seat }}
            label={`Drag ${seatName(seat)}'s life total to damage or drain`}
            className="seat-life"
          >
            {seat.life}
          </Draggable>
        ) : (
          <div className="seat-life">{seat.life}</div>
        )}
      </LifeControls>
      {reason && (
        <div className="seat-out">
          <Icon path={REASON_ICON[reason]} />
          Eliminated: {REASON_LABEL[reason]}
        </div>
      )}
      <ul className="seat-list" aria-label="Commanders">
        {seat.commanders.map((_, i) => {
          const text = `${commanderName(seat, i)} (tax ${(seat.commander_cast[i] ?? 0) * 2})`;
          return (
            <li key={i}>
              {onDeal ? (
                <Draggable
                  id={`commander-${seat.seat}-${i}`}
                  data={{ type: 'commander', seat: seat.seat, commander: i }}
                  label={`Drag commander damage from ${commanderName(seat, i)}`}
                  className="commander-chip"
                >
                  {text}
                </Draggable>
              ) : (
                text
              )}
            </li>
          );
        })}
      </ul>
      <ul className="seat-list" aria-label="Counters">
        {seat.poison > 0 && <li>Poison {seat.poison}</li>}
        {seat.energy > 0 && <li>Energy {seat.energy}</li>}
        {seat.experience > 0 && <li>Experience {seat.experience}</li>}
      </ul>
      {damage.length > 0 && (
        <ul className="seat-list" aria-label="Commander damage received">
          {damage.map((d) => (
            <li key={d.key}>
              {d.from}: {d.amount}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
