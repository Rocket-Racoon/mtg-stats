import type { GameState, LocalEvent } from '@mtg-stats/game-core';
import { useRef, useState, type KeyboardEvent, type RefObject } from 'react';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { damageTargets } from './DamageDialog';
import { MAX_AMOUNT } from './damage';
import { seatName } from './seat-info';

/** "Each opponent loses N", with an optional gain of the total (S-6.4.7). Enter confirms. */
export function GroupDrainDialog({
  state,
  source,
  isMine,
  returnFocusRef,
  onConfirm,
  onCancel,
}: {
  state: GameState;
  source: number;
  /** The source is this device's own seat. */
  isMine: boolean;
  returnFocusRef: RefObject<HTMLElement | null>;
  onConfirm: (event: LocalEvent) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState('1');
  const [gain, setGain] = useState(false);
  const amountRef = useRef<HTMLInputElement>(null);
  const seat = state.seats.find((s) => s.seat === source);
  if (!seat) return null;
  const opponents = damageTargets(state, source);
  const amount = Number(text);
  const valid = Number.isInteger(amount) && amount >= 1 && amount <= MAX_AMOUNT;
  const ready = valid && opponents.length > 0;

  const confirm = () => {
    if (ready) onConfirm({ type: 'group_drain', payload: { source_seat: source, amount, gain } });
  };
  const step = (by: number) =>
    setText(String(Math.min(MAX_AMOUNT, Math.max(1, (Math.trunc(amount) || 0) + by))));
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' || event.target instanceof HTMLButtonElement) return;
    event.preventDefault();
    confirm();
  };

  return (
    <ConfirmDialog
      title={`Each opponent of ${seatName(seat)} loses life`}
      confirmLabel="Confirm"
      pending={!ready}
      returnFocusRef={returnFocusRef}
      initialFocusRef={amountRef}
      onConfirm={confirm}
      onCancel={onCancel}
    >
      <div className="damage-form" onKeyDown={onKeyDown}>
        <div className="stepper">
          <button type="button" aria-label="Decrease amount" onClick={() => step(-1)}>
            −
          </button>
          <label>
            Amount
            <input
              ref={amountRef}
              type="number"
              inputMode="numeric"
              min={1}
              max={MAX_AMOUNT}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
          <button type="button" aria-label="Increase amount" onClick={() => step(1)}>
            +
          </button>
        </div>
        <label className="gain-total">
          <input type="checkbox" checked={gain} onChange={(e) => setGain(e.target.checked)} />
          Gain the total
        </label>
        <p className="drain-preview" role="status">
          {opponents.map(seatName).join(', ')} −{valid ? amount : '…'}
          {/* Hidden rather than absent, so that ticking the box does not move the buttons. */}
          <span style={{ visibility: gain ? 'visible' : 'hidden' }}>
            {' '}
            · {isMine ? 'You' : seatName(seat)} +{valid ? amount * opponents.length : '…'}
          </span>
        </p>
      </div>
    </ConfirmDialog>
  );
}
