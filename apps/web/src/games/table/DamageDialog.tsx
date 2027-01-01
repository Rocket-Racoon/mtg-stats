import type { GameState } from '@mtg-stats/game-core';
import { useEffect, useRef, useState, type KeyboardEvent, type RefObject } from 'react';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import {
  DRAIN_AVAILABLE,
  KIND_LABEL,
  MAX_AMOUNT,
  sourceKey,
  useLastAmounts,
  type Damage,
  type DamageKind,
} from './damage';
import { commanderName, seatName, seatsInOrder } from './seat-info';

export interface DamageRequest {
  source: number;
  commander: number;
  /** Null until chosen here (the seat menu flow). */
  target: number | null;
  /** The types on offer; the first one starts selected. */
  kinds: readonly DamageKind[];
}

/** The seats `source` can deal damage to: every other seat still in the game. */
export function damageTargets(state: GameState, source: number) {
  return seatsInOrder(state).filter((s) => s.seat !== source && s.elimination_reason === null);
}

/** Type, target and amount of one damage or drain (S-6.4.4). Enter confirms. */
export function DamageDialog({
  gameId,
  state,
  request,
  returnFocusRef,
  onConfirm,
  onCancel,
}: {
  gameId: string;
  state: GameState;
  request: DamageRequest;
  returnFocusRef: RefObject<HTMLElement | null>;
  onConfirm: (damage: Damage) => void;
  onCancel: () => void;
}) {
  const source = state.seats.find((s) => s.seat === request.source);
  const targets = damageTargets(state, request.source);
  const [kind, setKind] = useState<DamageKind>(request.kinds[0]!);
  const [commander, setCommander] = useState(request.commander);
  const [picked, setTarget] = useState(request.target);
  // Only an untouched choice follows the seats left: a picked target never changes by itself.
  const target = picked ?? targets[0]?.seat ?? 0;
  const gone = picked !== null && !targets.some((s) => s.seat === picked);
  /** Null until the player changes it: then it follows the source's last amount. */
  const [typed, setTyped] = useState<string | null>(null);
  const amountRef = useRef<HTMLInputElement>(null);
  const key = sourceKey(gameId, { kind, source: request.source, commander });
  const last = useLastAmounts((s) => s.amounts[key]);
  const text = typed ?? String(last ?? 1);
  const amount = Number(text);
  const valid = Number.isInteger(amount) && amount >= 1 && amount <= MAX_AMOUNT;
  const ready = valid && targets.some((s) => s.seat === target);
  // The picked seat was eliminated: close, as the page does for a dragged one.
  useEffect(() => {
    if (gone) onCancel();
  }, [gone, onCancel]);
  if (!source || gone) return null;

  const confirm = () => {
    if (ready) onConfirm({ kind, source: request.source, commander, target, amount });
  };
  const step = (by: number) =>
    setTyped(String(Math.min(MAX_AMOUNT, Math.max(1, (Math.trunc(amount) || 0) + by))));
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' || event.target instanceof HTMLButtonElement) return;
    event.preventDefault();
    confirm();
  };

  return (
    <ConfirmDialog
      title={`Deal damage from ${seatName(source)}`}
      confirmLabel="Confirm"
      pending={!ready}
      returnFocusRef={returnFocusRef}
      initialFocusRef={amountRef}
      onConfirm={confirm}
      onCancel={onCancel}
    >
      <div className="damage-form" onKeyDown={onKeyDown}>
        <label>
          Target
          <select value={target} onChange={(e) => setTarget(Number(e.target.value))}>
            {targets.map((s) => (
              <option key={s.seat} value={s.seat}>
                {seatName(s)}
              </option>
            ))}
          </select>
        </label>
        <fieldset>
          <legend>Type</legend>
          {request.kinds.map((k) => (
            <label key={k}>
              <input
                type="radio"
                name="damage-kind"
                checked={kind === k}
                disabled={k === 'drain' && !DRAIN_AVAILABLE}
                onChange={() => setKind(k)}
              />
              {KIND_LABEL[k]}
              {k === 'drain' && !DRAIN_AVAILABLE && ' (not available yet)'}
            </label>
          ))}
        </fieldset>
        {kind === 'commander' && source.commanders.length > 1 && (
          <label>
            Commander
            <select value={commander} onChange={(e) => setCommander(Number(e.target.value))}>
              {source.commanders.map((_, i) => (
                <option key={i} value={i}>
                  {commanderName(source, i)}
                </option>
              ))}
            </select>
          </label>
        )}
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
              onChange={(e) => setTyped(e.target.value)}
            />
          </label>
          <button type="button" aria-label="Increase amount" onClick={() => step(1)}>
            +
          </button>
        </div>
      </div>
    </ConfirmDialog>
  );
}
