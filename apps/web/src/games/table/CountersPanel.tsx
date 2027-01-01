import type { LocalEvent, Seat } from '@mtg-stats/game-core';
import { useEffect, useState } from 'react';
import { create } from 'zustand';
import { LifeControls, useLifeBatch, type LifeBatch } from './LifeControls';
import { seatName } from './seat-info';

/** "Show all counters", for every seat on this device. */
export const useCounterView = create<{ showAll: boolean }>()(() => ({ showAll: false }));

const ROWS = ['poison', 'energy', 'experience'] as const;
type RowName = (typeof ROWS)[number];

function CounterRow({
  name,
  label,
  text,
  allowed,
  batch,
}: {
  name: string;
  label: string;
  text: string;
  allowed: boolean;
  batch: LifeBatch;
}) {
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

  const present = ROWS.filter(
    (row) =>
      showAll ||
      seat[row] !== 0 ||
      { poison: poison.delta, energy: energy.delta, experience: experience.delta }[row] !== 0,
  );
  // While the panel is open a row never goes and new ones come below, so that no button moves
  // under a second tap. Turning "Show all counters" off, or closing, starts over.
  const [shown, setShown] = useState<{ showAll: boolean; rows: readonly RowName[] }>({
    showAll,
    rows: [],
  });
  const kept = open && (showAll || !shown.showAll) ? shown.rows : [];
  const rows = open ? [...kept, ...present.filter((row) => !kept.includes(row))] : [];
  if (showAll !== shown.showAll || rows.join() !== shown.rows.join()) {
    setShown({ showAll, rows });
  }

  const name = seatName(seat);
  const props = {
    poison: { label: 'Poison', text: `${seat.poison} / ${poisonThreshold}`, batch: poison },
    energy: { label: 'Energy', text: String(seat.energy), batch: energy },
    experience: { label: 'Experience', text: String(seat.experience), batch: experience },
  };
  return (
    <div
      id={id}
      className="seat-counters"
      role="group"
      aria-label="Counter controls"
      hidden={!open}
    >
      {/* Above the rows, so that it stays put as rows come and go. */}
      <label className="show-all">
        <input
          type="checkbox"
          checked={showAll}
          onChange={(e) => useCounterView.setState({ showAll: e.target.checked })}
        />
        Show all counters
      </label>
      {rows.map((row) => (
        <CounterRow key={row} name={name} allowed={allowed} {...props[row]} />
      ))}
      {rows.length === 0 && <p>No counters yet.</p>}
    </div>
  );
}
