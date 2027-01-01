import { useId, useRef, useState, type KeyboardEvent } from 'react';

/**
 * The actions of the own seat (S-6.4.6), as a disclosure: a button that shows plain buttons, so
 * Tab, Enter and Space are all it needs. Escape closes it.
 */
export function SeatMenu({ onConcede }: { onConcede: (opener: HTMLElement | null) => void }) {
  const [open, setOpen] = useState(false);
  const itemsId = useId();
  const toggleRef = useRef<HTMLButtonElement>(null);

  const onKeyDown = (event: KeyboardEvent) => {
    if (!open || event.key !== 'Escape') return;
    event.preventDefault();
    setOpen(false);
    toggleRef.current?.focus();
  };

  return (
    <div className="seat-menu" onKeyDown={onKeyDown}>
      <button
        type="button"
        ref={toggleRef}
        aria-expanded={open}
        aria-controls={open ? itemsId : undefined}
        onClick={() => setOpen(!open)}
      >
        Seat menu
      </button>
      {open && (
        <div id={itemsId}>
          <button
            type="button"
            onClick={() => {
              setOpen(false);
              onConcede(toggleRef.current);
            }}
          >
            Concede
          </button>
        </div>
      )}
    </div>
  );
}
