import type { LocalEvent, Seat } from '@mtg-stats/game-core';
import { useEffect } from 'react';
import { create } from 'zustand';
import { LifeControls, useLifeBatch, type LifeBatch } from './LifeControls';
import { seatName } from './seat-info';

/** "Show all counters", for every seat on this device. */
export const useCounterView = create<{ showAll: boolean }>()(() => ({ showAll: false }));

function CounterRow({
  name,
  label,
  value,
  text,
  allowed,
  batch,
}: {
  name: string;
  label: string;
  value: number;
  text: string;
  allowed: boolean;
  batch: LifeBatch;
}) {
  const showAll = useCounterView((s) => s.showAll);
  if (value === 0 && batch.delta === 0 && !showAll) return null;
  return (
    <LifeControls name={name} noun={label.toLowerCase()} allowed={allowed} batch={batch}>
      <div>
        <span className="counter-name">{label}</span>
        <span className="counter-value">{text}</span>
      </div>
    </LifeControls>
  );
}

/**
 * A seat's poison, energy and experience, batched like life (S-6.4.5). It stays mounted while
 * closed, so that closing it does not lose a pending change.
 */
export function CountersPanel({
  id,
  seat,
  open,
  allowed,
  poisonThreshold,
  onSend,
}: {
  id: string;
  seat: Seat;
  open: boolean;
  allowed: boolean;
  poisonThreshold: number;
  onSend: (event: LocalEvent) => void;
}) {
  const showAll = useCounterView((s) => s.showAll);
  const poison = useLifeBatch(
    allowed,
    (delta) => onSend({ type: 'poison_changed', payload: { seat: seat.seat, delta } }),
    seat.poison,
  );
  const counter = (which: 'energy' | 'experience') => (delta: number) =>
    onSend({ type: 'counter_changed', payload: { seat: seat.seat, counter: which, delta } });
  const energy = useLifeBatch(allowed, counter('energy'), seat.energy);
  const experience = useLifeBatch(allowed, counter('experience'), seat.experience);

  // Closing the panel sends what is pending: its badge can no longer be seen or discarded.
  const { flush: flushPoison } = poison;
  const { flush: flushEnergy } = energy;
  const { flush: flushExperience } = experience;
  useEffect(() => {
    if (open) return;
    flushPoison();
    flushEnergy();
    flushExperience();
  }, [open, flushPoison, flushEnergy, flushExperience]);

  const name = seatName(seat);
  const empty = [
    [seat.poison, poison.delta],
    [seat.energy, energy.delta],
    [seat.experience, experience.delta],
  ].every(([value, delta]) => value === 0 && delta === 0);
  return (
    <div
      id={id}
      className="seat-counters"
      role="group"
      aria-label="Counter controls"
      hidden={!open}
    >
      <CounterRow
        name={name}
        label="Poison"
        value={seat.poison}
        text={`${seat.poison} / ${poisonThreshold}`}
        allowed={allowed}
        batch={poison}
      />
      <CounterRow
        name={name}
        label="Energy"
        value={seat.energy}
        text={String(seat.energy)}
        allowed={allowed}
        batch={energy}
      />
      <CounterRow
        name={name}
        label="Experience"
        value={seat.experience}
        text={String(seat.experience)}
        allowed={allowed}
        batch={experience}
      />
      {empty && !showAll && <p>No counters yet.</p>}
      <label className="show-all">
        <input
          type="checkbox"
          checked={showAll}
          onChange={(e) => useCounterView.setState({ showAll: e.target.checked })}
        />
        Show all counters
      </label>
    </div>
  );
}
